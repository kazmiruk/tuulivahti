"""Fleet power curve: monotone map from the fleet's mean wind speed to production per capacity.

Purpose: the whole Finnish fleet reacts to one number, its mean 100 m wind speed, through a smooth
S-shaped curve (spread of turbines, wakes and curtailment flatten it). The nowcast needs the curve
both ways: forward (wind to production, to turn a wind forecast into megawatts) and backward
(production to the wind that would give it, the "effective wind" that the filter observes).
Inputs: pairs of fleet wind (m/s) and production divided by capacity (per unit) from a training
window that ends before the cutoff.
Outputs: `PowerCurve` with `power(wind)`, `invert(share)`, the slope, and the plateau; the fit is
the bin means of production per wind bin made non-decreasing with the pool-adjacent-violators
algorithm (isotonic regression, weighted by the number of samples in a bin).
Explained in: openspec/changes/m6-demo-prototype/design.md (D3) and docs/engine.md (section 7).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MIN_STEP = 1e-6  # smallest rise of the inverse so that it exists even on a plateau


class CurveError(ValueError):
    """The curve cannot be fitted (too few samples or no spread in wind)."""


def pool_adjacent_violators(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Non-decreasing least-squares fit to `values` with `weights` (isotonic regression)."""
    blocks: list[list[float]] = []  # [mean, weight, count]
    for value, weight in zip(values, weights, strict=True):
        blocks.append([float(value), float(weight), 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            mean2, weight2, count2 = blocks.pop()
            mean1, weight1, count1 = blocks.pop()
            total = weight1 + weight2
            blocks.append([(mean1 * weight1 + mean2 * weight2) / total, total, count1 + count2])
    return np.concatenate([np.full(int(count), mean) for mean, _, count in blocks])


@dataclass(frozen=True)
class PowerCurve:
    """Piecewise-linear monotone curve through `(wind[i], share[i])`, flat outside the knots."""

    wind: np.ndarray  # m/s, strictly increasing knots
    share: np.ndarray  # per unit of capacity, non-decreasing
    samples: int = 0

    @classmethod
    def fit(
        cls,
        wind: np.ndarray,
        share: np.ndarray,
        *,
        bin_width: float = 0.5,
        min_per_bin: int = 20,
        min_samples: int = 500,
    ) -> PowerCurve:
        wind, share = np.asarray(wind, float), np.asarray(share, float)
        ok = np.isfinite(wind) & np.isfinite(share) & (wind >= 0)
        wind, share = wind[ok], share[ok]
        if wind.size < min_samples:
            raise CurveError(f"{wind.size} samples, at least {min_samples} are needed")
        index = np.floor(wind / bin_width).astype(int)
        bins = np.unique(index)
        centres, means, counts = [], [], []
        for b in bins:
            chosen = index == b
            if chosen.sum() >= min_per_bin:
                centres.append(wind[chosen].mean())
                means.append(np.clip(share[chosen].mean(), 0.0, 1.0))
                counts.append(chosen.sum())
        if len(centres) < 5:
            raise CurveError("wind has too little spread to fit a curve")
        fitted = pool_adjacent_violators(np.array(means), np.array(counts, float))
        return cls(np.array(centres), np.clip(fitted, 0.0, 1.0), int(wind.size))

    def with_tail(self, longer: PowerCurve) -> PowerCurve:
        """This curve up to its last knot, then `longer` (never below this curve's last share).

        A short training window rarely holds the strongest winds, so its curve would end on a
        plateau that is too low; the tail of a curve fitted on a longer window supplies the part
        above the winds seen in the short window."""
        keep = longer.wind > self.wind[-1]
        tail_share = np.maximum(longer.share[keep], self.share[-1])
        return PowerCurve(
            np.concatenate([self.wind, longer.wind[keep]]),
            np.concatenate([self.share, tail_share]),
            self.samples,
        )

    @property
    def plateau(self) -> float:
        """Highest production share the curve reaches (below 1 for a real fleet)."""
        return float(self.share[-1])

    def power(self, wind: np.ndarray | float) -> np.ndarray:
        return np.interp(wind, self.wind, self.share)

    def _strict(self) -> np.ndarray:
        return self.share + MIN_STEP * np.arange(self.share.size)

    def invert(self, share: np.ndarray | float) -> np.ndarray:
        """Wind that gives `share` (m/s). On a flat part the lowest wind with that share is
        returned, so apply it only where `invertible` is true."""
        return np.interp(share, self._strict(), self.wind)

    def slope(self, wind: np.ndarray | float, *, half_width: float = 0.5) -> np.ndarray:
        """Production share per m/s around `wind` (central difference)."""
        w = np.asarray(wind, float)
        return (self.power(w + half_width) - self.power(w - half_width)) / (2.0 * half_width)

    def invertible(self, share: np.ndarray, *, low: float, high: float) -> np.ndarray:
        """Where `share` lies between `low` and `high` times the plateau (steep part)."""
        share = np.asarray(share, float)
        return (share >= low * self.plateau) & (share <= high * self.plateau)
