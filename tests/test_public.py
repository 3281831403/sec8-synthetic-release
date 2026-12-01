"""Public smoke tests for the synthetic release pipeline."""

from __future__ import annotations

from synrel import (
    advance,
    evaluate_release,
    laplace_noise,
    new_context,
    noisy_counts,
    parse_release,
)

SEED = "0123456789abcdef"


def _release(**over):
    raw = {
        "version": "synrel/2",
        "dataset": "census",
        "epsilon": 100000,
        "sensitivity": 1,
        "seed": SEED,
        "cohorts": [
            {"cohort": "north", "counts": {"a": 10, "b": 20}},
            {"cohort": "south", "counts": {"a": 5, "b": 7}},
        ],
        "budget_total": 1000,
        "budget_spent": 0,
    }
    raw.update(over)
    return raw


def test_public_version_must_match_exactly() -> None:
    assert parse_release(_release()) is not None
    assert parse_release(_release(version="synrel/2x")) is None


def test_public_seed_must_be_hexadecimal() -> None:
    assert parse_release(_release(seed="zzzzzzzzzzzzzzzz")) is None
    assert parse_release(_release(seed="0123456789abcde")) is None


def test_public_noise_is_reproducible_and_bounded() -> None:
    first = laplace_noise(SEED, "north:a", 100000, 1)
    assert first == laplace_noise(SEED, "north:a", 100000, 1)
    assert abs(first) <= 5000
    assert laplace_noise(SEED, "south:a", 100000, 1) != first


def test_public_noisy_counts_never_go_negative() -> None:
    cohort = {
        "cohort": "north",
        "counts": {f"c{index}": 0 for index in range(8)},
    }
    published = noisy_counts(cohort, SEED, 1000, 1000)
    assert all(value >= 0 for value in published["counts"].values())
    assert min(published["counts"].values()) == 0


def test_public_budget_must_cover_the_cells() -> None:
    record = parse_release(_release(budget_total=3, budget_spent=1))
    assert evaluate_release(record)["reason"] == "budget-exceeded"