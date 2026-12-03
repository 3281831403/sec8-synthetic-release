"""Differentially private synthetic release: envelope, noise, budget and release stages."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import string

STAGES = ("received", "parsed", "noisy", "accounted", "released")
VERSION = "synrel/2"
MIN_EPSILON = 1_000
MAX_EPSILON = 1_000_000
MAX_SENSITIVITY = 1_000
MAX_COHORTS = 32
MAX_CELLS = 64
MAX_COUNT = 1_000_000_000
_NAME_CHARS = frozenset(string.ascii_lowercase + string.digits + "-_")
_HEX = frozenset("0123456789abcdef")


def _name_ok(name):
    if not isinstance(name, str) or not 1 <= len(name) <= 32:
        return False
    if name[0] in "-_" or name[-1] in "-_":
        return False
    return all(ch in _NAME_CHARS for ch in name)


def _seed_ok(seed):
    if not isinstance(seed, str) or not 16 <= len(seed) <= 64:
        return False
    if len(seed) % 2:
        return False
    return all(ch in _HEX for ch in seed.lower())


def _round_away(value):
    if value >= 0:
        return int(value + 0.5)
    return -int(-value + 0.5)


def laplace_noise(seed, key, epsilon, sensitivity):
    """Return one integer Laplace draw, reproducible for a given key."""
    if not _seed_ok(seed):
        return None
    if not isinstance(key, str) or not 1 <= len(key) <= 96:
        return None
    if not isinstance(epsilon, int) or isinstance(epsilon, bool):
        return None
    if not MIN_EPSILON <= epsilon <= MAX_EPSILON:
        return None
    if not isinstance(sensitivity, int) or isinstance(sensitivity, bool):
        return None
    if not 1 <= sensitivity <= MAX_SENSITIVITY:
        return None
    scale = sensitivity * 1_000_000 / epsilon
    digest = hashlib.sha256(
        f"{seed.lower()}|{key}|{epsilon}|{sensitivity}".encode("utf-8")
    ).hexdigest()
    u = (int(digest[:15], 16) + 0.5) / float(1 << 60)
    if u < 0.5:
        delta = math.log(2.0 * u) * scale
    else:
        delta = -math.log(2.0 * (1.0 - u)) * scale
    return _round_away(delta)


def noisy_counts(cohort, seed, epsilon, sensitivity):
    """Publish one cohort's counts with reproducible noise, floored at zero."""
    if not isinstance(cohort, dict):
        return None
    name = cohort.get("cohort")
    counts = cohort.get("counts")
    if not _name_ok(name):
        return None
    if not isinstance(counts, dict) or not 1 <= len(counts) <= MAX_CELLS:
        return None
    out = {}
    for category, count in counts.items():
        if not _name_ok(category):
            return None
        if not isinstance(count, int) or isinstance(count, bool):
            return None
        if not 0 <= count <= MAX_COUNT:
            return None
        noise = laplace_noise(seed, f"{name}:{category}", epsilon, sensitivity)
        if noise is None:
            return None
        out[category] = max(0, count + noise)
    return {"cohort": name, "counts": out}


def parse_release(raw):
    """Parse one release envelope into a canonical record."""
    if not isinstance(raw, dict):
        return None
    if raw.get("version") != VERSION:
        return None
    dataset = raw.get("dataset")
    if not _name_ok(dataset):
        return None
    epsilon = raw.get("epsilon")
    if not isinstance(epsilon, int) or isinstance(epsilon, bool):
        return None
    if not MIN_EPSILON <= epsilon <= MAX_EPSILON:
        return None
    sensitivity = raw.get("sensitivity")
    if not isinstance(sensitivity, int) or isinstance(sensitivity, bool):
        return None
    if not 1 <= sensitivity <= MAX_SENSITIVITY:
        return None
    seed = raw.get("seed")
    if not _seed_ok(seed):
        return None
    seed = seed.lower()
    cohorts = raw.get("cohorts")
    if not isinstance(cohorts, list) or not 1 <= len(cohorts) <= MAX_COHORTS:
        return None
    seen = set()
    folded = []
    for cohort in cohorts:
        if not isinstance(cohort, dict):
            return None
        name = cohort.get("cohort")
        if not _name_ok(name) or name in seen:
            return None
        seen.add(name)
        counts = cohort.get("counts")
        if not isinstance(counts, dict) or not 1 <= len(counts) <= MAX_CELLS:
            return None
        cells = {}
        for category, count in counts.items():
            if not _name_ok(category):
                return None
            if not isinstance(count, int) or isinstance(count, bool):
                return None
            if not 0 <= count <= MAX_COUNT:
                return None
            cells[category] = count
        folded.append({"cohort": name, "counts": cells})
    total = raw.get("budget_total")
    spent = raw.get("budget_spent")
    if not isinstance(total, int) or isinstance(total, bool) or total < 1:
        return None
    if not isinstance(spent, int) or isinstance(spent, bool):
        return None
    if not 0 <= spent <= total:
        return None
    return {
        "version": VERSION,
        "dataset": dataset,
        "epsilon": epsilon,
        "sensitivity": sensitivity,
        "seed": seed,
        "cohorts": folded,
        "budget_total": total,
        "budget_spent": spent,
    }


def evaluate_release(record, policy=None):
    """Check the privacy budget and the release policy."""
    invalid = {"allowed": False, "reason": "invalid-release", "cost": 0, "remaining": 0}
    if not isinstance(record, dict):
        return invalid
    cohorts = record.get("cohorts")
    total = record.get("budget_total")
    spent = record.get("budget_spent")
    if not isinstance(cohorts, list) or not isinstance(total, int) or not isinstance(spent, int):
        return invalid
    cell_cost = 1
    if isinstance(policy, dict):
        override = policy.get("cell_cost")
        if isinstance(override, int) and not isinstance(override, bool) and override > 0:
            cell_cost = override
    cost = sum(len(cohort["counts"]) for cohort in cohorts) * cell_cost
    if spent + cost > total:
        return {"allowed": False, "reason": "budget-exceeded", "cost": cost, "remaining": total - spent}
    if isinstance(policy, dict):
        ceiling = policy.get("max_epsilon")
        if isinstance(ceiling, int) and not isinstance(ceiling, bool) and record.get("epsilon") > ceiling:
            return {"allowed": False, "reason": "epsilon-too-large", "cost": cost, "remaining": total - spent}
        floor = policy.get("min_cohorts")
        if isinstance(floor, int) and not isinstance(floor, bool) and len(cohorts) < floor:
            return {"allowed": False, "reason": "cohorts-short", "cost": cost, "remaining": total - spent}
    return {"allowed": True, "reason": "ok", "cost": cost, "remaining": total - spent - cost}


def new_context():
    """Create a fresh release context parked at the received stage."""
    return {
        "stage": "received",
        "release": None,
        "noisy": None,
        "accounted": None,
        "released": None,
        "audit": [],
        "checkpoint": {
            "stage": "received",
            "release": None,
            "noisy": None,
            "accounted": None,
            "released": None,
        },
    }


def _checkpoint(ctx):
    ctx["checkpoint"] = {
        "stage": ctx["stage"],
        "release": copy.deepcopy(ctx["release"]),
        "noisy": copy.deepcopy(ctx["noisy"]),
        "accounted": copy.deepcopy(ctx["accounted"]),
        "released": copy.deepcopy(ctx["released"]),
    }


def advance(ctx, stage, payload=None):
    """Move exactly one stage forward."""
    if not isinstance(ctx, dict) or stage not in STAGES:
        return False
    current = STAGES.index(ctx["stage"]) if ctx.get("stage") in STAGES else -1
    if STAGES.index(stage) != current + 1:
        ctx["audit"].append("out-of-order:" + str(stage))
        return False
    if not isinstance(payload, dict):
        return False
    if stage == "parsed":
        ctx["release"] = copy.deepcopy(payload)
    elif stage == "noisy":
        ctx["noisy"] = copy.deepcopy(payload)
    elif stage == "accounted":
        ctx["accounted"] = copy.deepcopy(payload)
    elif stage == "released":
        ctx["released"] = copy.deepcopy(payload)
    ctx["stage"] = stage
    ctx["audit"].append("stage:" + stage)
    _checkpoint(ctx)
    return True


def rollback(ctx, reason="rollback"):
    """Restore the most recent stage checkpoint."""
    if not isinstance(ctx, dict):
        return None
    checkpoint = ctx.get("checkpoint")
    if isinstance(checkpoint, dict):
        ctx["stage"] = checkpoint.get("stage", "received")
        ctx["release"] = copy.deepcopy(checkpoint.get("release"))
        ctx["noisy"] = copy.deepcopy(checkpoint.get("noisy"))
        ctx["accounted"] = copy.deepcopy(checkpoint.get("accounted"))
        ctx["released"] = copy.deepcopy(checkpoint.get("released"))
    ctx["audit"].append("rollback:" + str(reason))
    return ctx


def _fingerprint(record, published, cost):
    payload = {
        "version": record.get("version"),
        "dataset": record.get("dataset"),
        "epsilon": record.get("epsilon"),
        "sensitivity": record.get("sensitivity"),
        "seed": record.get("seed"),
        "cohorts": [
            {
                "cohort": cohort["cohort"],
                "counts": {
                    category: (published.get(cohort["cohort"]) or {}).get(category, 0)
                    for category in sorted(cohort["counts"])
                },
            }
            for cohort in sorted(
                record.get("cohorts") or [], key=lambda cohort: cohort["cohort"]
            )
        ],
        "cost": cost,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def run_release(raw, policy=None):
    """Drive one release: parse, add noise, account the budget, publish."""
    ctx = new_context()

    def result(allowed, reason, fingerprint=None):
        released = ctx.get("released") or {}
        return {
            "dataset": (ctx.get("release") or {}).get("dataset"),
            "allowed": bool(allowed),
            "reason": reason,
            "stage": ctx["stage"],
            "cells": released.get("cells", 0),
            "counts": copy.deepcopy(released.get("published") or {}),
            "fingerprint": fingerprint,
            "audit": list(ctx["audit"]),
        }

    record = parse_release(raw)
    if record is None:
        ctx["audit"].append("parse-failed")
        return result(False, "invalid-release")
    advance(ctx, "parsed", record)
    decision = evaluate_release(record, policy)
    if not decision["allowed"]:
        return result(False, decision["reason"], _fingerprint(record, {}, 0))
    published = {}
    cells = 0
    for cohort in record["cohorts"]:
        noisy = noisy_counts(cohort, record["seed"], record["epsilon"], record["sensitivity"])
        if noisy is None:
            ctx["audit"].append("noise-failed")
            return result(False, "invalid-cohort", _fingerprint(record, {}, 0))
        published[cohort["cohort"]] = noisy["counts"]
        cells += len(noisy["counts"])
    advance(ctx, "noisy", {"published": published})
    advance(
        ctx,
        "accounted",
        {"cost": decision["cost"], "remaining": decision["remaining"]},
    )
    advance(ctx, "released", {"cells": cells, "published": published})
    return result(True, "ok", _fingerprint(record, published, decision["cost"]))