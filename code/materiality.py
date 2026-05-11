"""Unified materiality scoring across sources.

Phase 3 unifies the per-source scoring rules into one shared scale + audit
shape. Every event — CT.gov diff, SEC filing, future FDA actions — runs
through ``score_*`` here and persists the same ``MaterialityResult`` shape
in ``event.evidence['materiality']``.

Design:

  * **Signals** are atomic, weighted observations ("status changed to
    TERMINATED", "asset 'EB05' mentioned", "high-signal 8-K item 8.01"). A
    list of Signals deterministically derives a 0-100 score.
  * **Score → Materiality bucket**: 0 = skip, 1-39 = LOW, 40-69 = MEDIUM,
    70+ = HIGH.
  * **Rationale** is a one-sentence human summary of the strongest signals.

Both pipelines call the source-specific scorer, store the structured
``MaterialityResult`` on the event, and use the bucketed enum for the
existing ``Event.materiality`` column.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from readout.diff.engine import ChangeMagnitude, DiffResult
from readout.models import Materiality

# --------------------------------------------------------------------------- #
# Bands
# --------------------------------------------------------------------------- #

SCORE_HIGH = 70
SCORE_MEDIUM = 40
SCORE_LOW = 1
SCORE_MAX = 100


def bucket(score: int) -> Materiality | None:
    """Map a numeric score to a Materiality enum value.

    Returns ``None`` for sub-threshold scores — caller should skip emitting
    an event entirely in that case.
    """
    if score >= SCORE_HIGH:
        return Materiality.HIGH
    if score >= SCORE_MEDIUM:
        return Materiality.MEDIUM
    if score >= SCORE_LOW:
        return Materiality.LOW
    return None


def _clamp(score: int) -> int:
    return max(0, min(SCORE_MAX, score))


# --------------------------------------------------------------------------- #
# Data shapes
# --------------------------------------------------------------------------- #


@dataclass
class Signal:
    """One atomic contribution to the materiality score.

    ``kind`` is a short categorical handle (``field_change``,
    ``keyword_match``, ``asset_hit``, ``alias_hit``, ``item_match``,
    ``first_seen``). ``label`` is human-readable. ``weight`` adds to the
    score; can be negative to penalise (e.g. low-signal items).
    """

    kind: str
    label: str
    weight: int
    detail: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.detail is None:
            d.pop("detail")
        return d


@dataclass
class MaterialityResult:
    materiality: Materiality | None
    score: int
    rationale: str
    signals: list[Signal] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "materiality": self.materiality.value if self.materiality else None,
            "score": self.score,
            "rationale": self.rationale,
            "signals": [s.to_dict() for s in self.signals],
        }

    @property
    def is_emit(self) -> bool:
        return self.materiality is not None


def _summarise(score: int, top_signals: list[Signal]) -> str:
    if not top_signals:
        return "no signal"
    head = ", ".join(s.label for s in top_signals[:3])
    if len(top_signals) > 3:
        head += f" (+{len(top_signals) - 3} more)"
    bucket_name = (bucket(score).value.upper() if bucket(score) else "SKIP")
    return f"{bucket_name} ({score}/100): {head}"


def _result(signals: list[Signal]) -> MaterialityResult:
    """Sum signal weights, bucket, build rationale."""
    score = _clamp(sum(s.weight for s in signals))
    ranked = sorted(signals, key=lambda s: -s.weight)
    return MaterialityResult(
        materiality=bucket(score),
        score=score,
        rationale=_summarise(score, ranked),
        signals=ranked,
    )


# --------------------------------------------------------------------------- #
# CT.gov scorer
# --------------------------------------------------------------------------- #


_MAGNITUDE_WEIGHT = {
    ChangeMagnitude.LARGE: 30,
    ChangeMagnitude.MODERATE: 15,
    ChangeMagnitude.SMALL: 5,
}


def score_ctgov_first_seen(nct_id: str) -> MaterialityResult:
    """Materiality for a brand-new CT.gov record (no prior baseline)."""
    return _result(
        [
            Signal(
                kind="first_seen",
                label=f"{nct_id} first snapshot recorded",
                weight=SCORE_LOW,  # surfaces as LOW
                detail={"nct_id": nct_id},
            )
        ]
    )


def score_ctgov_diff(diff_result: DiffResult) -> MaterialityResult:
    """Materiality for a CT.gov registry change.

    Each ``Change`` contributes the magnitude weight. A small bonus is
    awarded for breadth (more categories changed = more likely meaningful).
    """
    signals: list[Signal] = []
    for change in diff_result.changes:
        weight = _MAGNITUDE_WEIGHT.get(change.magnitude, 0)
        if not weight:
            continue
        signals.append(
            Signal(
                kind="field_change",
                label=_change_label(change),
                weight=weight,
                detail={
                    "field": change.field,
                    "category": change.category.value,
                    "magnitude": change.magnitude.value,
                    "op": change.op,
                },
            )
        )
    n_categories = len({c.category for c in diff_result.changes})
    if n_categories >= 2:
        signals.append(
            Signal(
                kind="breadth",
                label=f"{n_categories} change categories touched",
                weight=5 * (n_categories - 1),
            )
        )
    return _result(signals)


def _change_label(change) -> str:
    """Compact human label for a single CT.gov change."""
    if change.op == "added":
        rendered = _render_value(change.new)
        return f"{change.field} added: {rendered}"
    if change.op == "removed":
        rendered = _render_value(change.old)
        return f"{change.field} removed: {rendered}"
    return f"{change.field}: {_render_value(change.old)} → {_render_value(change.new)}"


def _render_value(v) -> str:
    if v is None:
        return "∅"
    if isinstance(v, list):
        joined = ", ".join(str(x) for x in v[:3])
        if len(v) > 3:
            joined += f", … (+{len(v) - 3})"
        return f"[{joined}]"
    s = str(v)
    if len(s) > 60:
        return s[:59] + "…"
    return s


# --------------------------------------------------------------------------- #
# SEC scorer
# --------------------------------------------------------------------------- #


# Per-hit weights (with a cap so one filing mentioning FDA 50 times doesn't
# overwhelm a more meaningful 8-K).
SEC_ASSET_WEIGHT = 30
SEC_ALIAS_WEIGHT = 10
SEC_CLINICAL_WEIGHT = 8
SEC_REGULATORY_WEIGHT = 8

SEC_ASSET_MAX_TOTAL = 60
SEC_ALIAS_MAX_TOTAL = 20
SEC_CLINICAL_MAX_TOTAL = 25
SEC_REGULATORY_MAX_TOTAL = 25

SEC_HIGH_ITEM_BONUS = 12
SEC_LOW_ONLY_PENALTY = -15

# Bonus when an asset hit AND a clinical/regulatory keyword both appear in
# the same filing — the plan's textbook HIGH-materiality combination.
SEC_COMPOUND_BONUS = 20


def score_sec_filing(match_report, *, items: list[str]) -> MaterialityResult:
    """Materiality for an SEC 8-K / 6-K filing.

    The company's own SEC filings *always* mention the company name, so an
    alias hit alone is not signal — it's a baseline. Same for the form's
    item codes: they modulate, they don't qualify.

    Emit only when at least one **content** signal is present:
      * a watched **asset** name, OR
      * a **clinical** keyword, OR
      * a **regulatory** keyword

    Once that bar is met, alias hits and item-codes shift the score up or
    down. Filings with only low-signal items (e.g. 5.02 officer changes)
    are penalised so they fall below the LOW threshold.
    """
    from readout.adapters.sec_keywords import (
        HIGH_SIGNAL_ITEMS_8K,
        LOW_SIGNAL_ITEMS_8K,
    )

    asset_keywords = match_report.matched_keywords("asset")
    alias_keywords = match_report.matched_keywords("alias")
    clinical_keywords = match_report.matched_keywords("clinical")
    regulatory_keywords = match_report.matched_keywords("regulatory")

    has_content_signal = bool(asset_keywords or clinical_keywords or regulatory_keywords)
    if not has_content_signal:
        return MaterialityResult(
            materiality=None,
            score=0,
            rationale="no asset / clinical / regulatory signal",
            signals=[],
        )

    signals: list[Signal] = []
    if asset_keywords:
        weight = min(len(asset_keywords) * SEC_ASSET_WEIGHT, SEC_ASSET_MAX_TOTAL)
        signals.append(
            Signal(
                kind="asset_hit",
                label=f"asset mentioned: {', '.join(asset_keywords[:3])}",
                weight=weight,
                detail={"keywords": asset_keywords},
            )
        )
    if clinical_keywords:
        weight = min(len(clinical_keywords) * SEC_CLINICAL_WEIGHT, SEC_CLINICAL_MAX_TOTAL)
        signals.append(
            Signal(
                kind="keyword_match",
                label=f"clinical keywords: {', '.join(clinical_keywords[:4])}",
                weight=weight,
                detail={"category": "clinical", "keywords": clinical_keywords},
            )
        )
    if regulatory_keywords:
        weight = min(len(regulatory_keywords) * SEC_REGULATORY_WEIGHT, SEC_REGULATORY_MAX_TOTAL)
        signals.append(
            Signal(
                kind="keyword_match",
                label=f"regulatory keywords: {', '.join(regulatory_keywords[:4])}",
                weight=weight,
                detail={"category": "regulatory", "keywords": regulatory_keywords},
            )
        )
    if alias_keywords:
        # alias is a small modulator (the filing already lives at the
        # company's CIK; the alias appearing in body just confirms it).
        signals.append(
            Signal(
                kind="alias_hit",
                label=f"company alias mentioned: {', '.join(alias_keywords[:3])}",
                weight=min(len(alias_keywords) * SEC_ALIAS_WEIGHT, SEC_ALIAS_MAX_TOTAL),
                detail={"keywords": alias_keywords},
            )
        )

    if asset_keywords and (clinical_keywords or regulatory_keywords):
        # The textbook HIGH-materiality combination per the MVP plan: a
        # watched asset mentioned alongside clinical or regulatory action
        # language is the strongest deterministic signal we can build.
        signals.append(
            Signal(
                kind="compound",
                label="asset + clinical/regulatory keywords in same filing",
                weight=SEC_COMPOUND_BONUS,
            )
        )

    items_set = {i.strip() for i in items if i and i.strip()}
    high_items = sorted(items_set & HIGH_SIGNAL_ITEMS_8K)
    low_items = sorted(items_set & LOW_SIGNAL_ITEMS_8K)
    if high_items:
        signals.append(
            Signal(
                kind="item_match",
                label=f"high-signal 8-K items: {', '.join(high_items)}",
                weight=SEC_HIGH_ITEM_BONUS,
                detail={"items": high_items},
            )
        )
    if items_set and items_set.issubset(LOW_SIGNAL_ITEMS_8K):
        signals.append(
            Signal(
                kind="item_match",
                label=f"only low-signal 8-K items: {', '.join(low_items)}",
                weight=SEC_LOW_ONLY_PENALTY,
                detail={"items": low_items},
            )
        )

    return _result(signals)
