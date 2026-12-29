"""Summary statistics for paired benchmark rounds."""

import random
from dataclasses import dataclass
from statistics import median


@dataclass(frozen=True)
class Comparison:
    baseline: float
    candidate: float
    delta: float
    low: float
    high: float
    percent: float


def percentile(values: list[float], q: float) -> float:
    if not values:
        raise ValueError("percentile of empty data")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    below = int(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def compare(baseline: list[float], candidate: list[float], resamples: int = 10_000) -> Comparison:
    """Median per-round delta with a seeded bootstrap 95% confidence interval."""
    if not baseline or len(baseline) != len(candidate):
        raise ValueError("rounds must be non-empty and paired")
    deltas = [c - b for b, c in zip(baseline, candidate)]
    rng = random.Random(0)
    medians = [median(rng.choices(deltas, k=len(deltas))) for _ in range(resamples)]
    delta, base = median(deltas), median(baseline)
    return Comparison(
        baseline=base,
        candidate=median(candidate),
        delta=delta,
        low=percentile(medians, 2.5),
        high=percentile(medians, 97.5),
        percent=100 * delta / base if base else 0.0,
    )
