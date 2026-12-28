"""Secret Operating Point: bounded, deterministic threshold jitter (Stage 16, chunk 16.8, R8).

With MIT-licensed source code, static default thresholds (5%/15%/25%/40%, 40 words, 0.70 overlap)
are public. When ``threshold_key`` (derived from ``shield.seed``) is present and
``threshold_jitter_fraction > 0``, operating ceilings are shifted deterministically **downward**
into ``[base * (1 - fraction), base]`` per deployment or per account. Jitter never loosens a
limit above the operator's configured ceiling, and monotonicity invariants are preserved.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from uuid import UUID

    from spoldzielnia_ai.core.settings import ShieldSettings

EXPERT_RATIO_CAP = 0.95
_RISK_JITTER_DELTA = 0.03


def _unit_float(key: bytes, scope: str) -> float:
    """Deterministic float in ``[0.0, 1.0)`` from ``HMAC-SHA256(key, scope)``."""
    digest = hmac.new(key, scope.encode(), hashlib.sha256).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def jitter_down(key: bytes, scope: str, base: float, fraction: float) -> float:
    """Shift ``base`` deterministically into ``[base * (1 - fraction), base]``."""
    if fraction <= 0.0 or base <= 0.0:
        return base
    return base * (1.0 - fraction * _unit_float(key, scope))


def jitter_symmetric(key: bytes, scope: str, base: float, delta: float) -> float:
    """Shift ``base`` deterministically into ``[base - delta, base + delta]``."""
    if delta <= 0.0:
        return base
    return base + (2.0 * _unit_float(key, scope) - 1.0) * delta


def effective_coverage_ratios(
    settings: ShieldSettings,
    threshold_key: bytes | None,
    user_id: UUID,
    limit_multiplier: float = 1.0,
) -> dict[str, float]:
    """Effective coverage ratio limits for ``user_id`` keyed by window label (24h/7d/30d/90d).

    Monotonic (``24h <= 7d <= 30d <= 90d``) and never above each window's configured ceiling.
    """
    ordered = (
        ("24h", settings.coverage_24h_max),
        ("7d", settings.coverage_7d_max),
        ("30d", settings.coverage_30d_max),
        ("90d", settings.coverage_90d_max),
    )
    caps: list[tuple[str, float]] = []
    for name, base in ordered:
        cap = (
            min(round(base * limit_multiplier, 10), EXPERT_RATIO_CAP)
            if limit_multiplier > 1.0
            else base
        )
        caps.append((name, cap))

    fraction = settings.threshold_jitter_fraction
    if threshold_key is None or fraction <= 0.0:
        return dict(caps)

    out: dict[str, float] = {}
    prev = 0.0
    for name, cap in caps:
        raw = jitter_down(threshold_key, f"cov|{user_id}|{name}", cap, fraction)
        # Preserve monotonicity while staying strictly <= cap (since caps are monotonic).
        value = min(max(raw, prev), cap)
        out[name] = value
        prev = value
    return out


def effective_verbatim_limits(
    settings: ShieldSettings, threshold_key: bytes | None
) -> tuple[float, float, int]:
    """Effective ``(overlap_max, rouge_l_max, span_max_words)`` for this deployment."""
    fraction = settings.threshold_jitter_fraction
    if threshold_key is None or fraction <= 0.0:
        return (
            settings.verbatim_overlap_max,
            settings.verbatim_rouge_l_max,
            settings.verbatim_span_max_words,
        )
    overlap = jitter_down(
        threshold_key, "verbatim|overlap", settings.verbatim_overlap_max, fraction
    )
    rouge = jitter_down(threshold_key, "verbatim|rouge_l", settings.verbatim_rouge_l_max, fraction)
    span_f = jitter_down(
        threshold_key, "verbatim|span", float(settings.verbatim_span_max_words), fraction
    )
    span = max(5, min(settings.verbatim_span_max_words, int(span_f)))
    return overlap, rouge, span


def effective_semantic_min_queries(
    settings: ShieldSettings, threshold_key: bytes | None, user_id: UUID
) -> int:
    """Effective minimum query count before semantic scoring activates for ``user_id``."""
    base = settings.semantic_min_queries
    if threshold_key is None or settings.threshold_jitter_fraction <= 0.0:
        return base
    low = max(3, base - 1)
    high = base + 2
    span = high - low + 1
    offset = int(_unit_float(threshold_key, f"sem_min|{user_id}") * span)
    return min(low + offset, high)


def effective_risk_levels(
    settings: ShieldSettings, threshold_key: bytes | None
) -> tuple[float, float, float]:
    """Effective ``(elevated, high, critical)`` preserving ``elevated < high < critical``."""
    elevated, high, critical = settings.risk_elevated, settings.risk_high, settings.risk_critical
    if threshold_key is None or settings.threshold_jitter_fraction <= 0.0:
        return elevated, high, critical
    delta = min(_RISK_JITTER_DELTA, settings.threshold_jitter_fraction * 0.2)
    # Tightening bias: shift within [-delta, 0] for critical safety, or narrow symmetric for e/h
    # while never loosening above operator thresholds and keeping strict ordering.
    e_raw = jitter_symmetric(threshold_key, "risk|elevated", elevated, delta)
    h_raw = jitter_symmetric(threshold_key, "risk|high", high, delta)
    e = min(max(e_raw, 0.05), elevated, critical - 0.04)
    h = min(max(h_raw, e + 0.02), high, critical - 0.02)
    if not (e < h < critical):
        return elevated, high, critical
    return e, h, critical
