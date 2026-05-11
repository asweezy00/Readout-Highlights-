"""Turn an :class:`EventCluster` into a canonical LLM-ready evidence payload.

The payload is a deterministic JSON-serialisable dict so that hashing it
produces a stable cache key across runs. Ordering of dict keys is fixed by
``json.dumps(..., sort_keys=True)``; lists are not reordered (their order
*is* the evidence).

The shape intentionally trims each event to its load-bearing fields:

  * source + external_id + type + score/materiality/rationale
  * title + summary
  * the top signals (trimmed to the fields the LLM actually needs)
  * for CT.gov: a compact list of changes (field / op / old / new)
  * for SEC: matched terms + top excerpts

We do NOT include full normalized records or full payloads — they'd blow
up context for no narrative benefit.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from readout.models import Event, EventCluster

MAX_CHANGES_PER_EVENT = 10
MAX_EXCERPTS_PER_EVENT = 8
MAX_SIGNALS_PER_EVENT = 8


def build_cluster_evidence(cluster: EventCluster) -> dict[str, Any]:
    """Canonical evidence dict for one cluster. Deterministic output for
    stable hashing."""
    members = list(cluster.members)
    events_payload = [_event_payload(e) for e in members]

    return {
        "cluster": {
            "id": cluster.id,
            "title": cluster.title,
            "materiality": cluster.materiality.value,
            "score": cluster.score,
            "period_start": cluster.period_start.date().isoformat(),
            "period_end": cluster.period_end.date().isoformat(),
            "member_count": cluster.member_count,
            "sources": list(cluster.sources),
            "company": {
                "ticker": cluster.company.ticker,
                "name": cluster.company.name,
            },
            "asset": (
                {"name": cluster.asset.name, "indication": cluster.asset.indication}
                if cluster.asset is not None
                else None
            ),
        },
        "events": events_payload,
    }


def evidence_hash(evidence: dict[str, Any]) -> str:
    """Stable SHA-256 of the canonical JSON encoding."""
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def canonical_json(evidence: dict[str, Any]) -> str:
    """Canonical JSON encoding used for the LLM user message."""
    return json.dumps(evidence, sort_keys=True, separators=(",", ":"), default=str)


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #


def _event_payload(event: Event) -> dict[str, Any]:
    ev = event.evidence or {}
    materiality_bd = ev.get("materiality") or {}
    signals = (materiality_bd.get("signals") or [])[:MAX_SIGNALS_PER_EVENT]

    payload: dict[str, Any] = {
        "id": event.id,
        "source": event.source_type.value,
        "external_id": event.external_id,
        "event_type": event.event_type.value,
        "materiality": event.materiality.value,
        "score": event.score,
        "title": event.title,
        "summary": event.summary,
        "rationale": event.rationale,
        "source_published_at": (
            event.source_published_at.date().isoformat()
            if event.source_published_at is not None
            else None
        ),
        "detected_at": event.detected_at.date().isoformat(),
        "signals": [_signal_summary(s) for s in signals],
    }

    # Source-specific evidence trims
    if ev.get("source") == "ctgov":
        changes = (ev.get("changes") or [])[:MAX_CHANGES_PER_EVENT]
        payload["ctgov"] = {
            "url": ev.get("ctgov_url"),
            "changes": [_change_summary(c) for c in changes],
        }
    elif ev.get("source") == "sec":
        payload["sec"] = {
            "form": ev.get("form"),
            "items": list(ev.get("items") or []),
            "primary_document_url": ev.get("primary_document_url"),
            "filing_landing_url": ev.get("filing_landing_url"),
            "matched_assets": list(ev.get("matched_assets") or []),
            "matched_clinical_keywords": list(ev.get("matched_clinical_keywords") or []),
            "matched_regulatory_keywords": list(ev.get("matched_regulatory_keywords") or []),
            "matched_aliases": list(ev.get("matched_aliases") or []),
            "excerpts": [
                _excerpt_summary(x) for x in (ev.get("excerpts") or [])[:MAX_EXCERPTS_PER_EVENT]
            ],
        }
    return payload


def _signal_summary(signal: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": signal.get("kind"),
        "label": signal.get("label"),
        "weight": signal.get("weight"),
    }


def _change_summary(change: dict[str, Any]) -> dict[str, Any]:
    return {
        "field": change.get("field"),
        "category": change.get("category"),
        "magnitude": change.get("magnitude"),
        "op": change.get("op"),
        "old": change.get("old"),
        "new": change.get("new"),
    }


def _excerpt_summary(excerpt: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": excerpt.get("kind"),
        "keyword": excerpt.get("keyword"),
        "excerpt": excerpt.get("excerpt"),
    }
