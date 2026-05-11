"""Compose a research memo body from cited deterministic events.

This module is a curated excerpt from Readout's ``services/memos.py``. The
full file also wires evidence-candidate selection and DB persistence; what
matters for review is the *body composition* — how a list of cited
``Event`` rows turns into a memo body markdown the analyst can extend.

Design decision worth flagging:

  Before this code, a freshly-created memo opened with empty section
  headings (``## Executive Summary`` / ``## Thesis`` / etc.). Analysts
  saw a blank page and quit. The fix here doesn't replace the analyst's
  judgment — it pre-fills the *evidence-grounded* sections (Executive
  Summary auto-line, Key Evidence bullets with event links + rationales
  + source-specific snippets, Source Appendix table) and leaves the
  *analyst-owned* sections (Thesis, Risks, Open Questions) as labelled
  prompts. The reader can tell at a glance which lines came from data
  and which need their judgment.

Imports point at the rest of the (private) Readout codebase — the
``Event`` ORM, the ``SourceType`` / ``Materiality`` enums. This file is
for reading, not executing.
"""

from __future__ import annotations

from datetime import datetime

from readout.models import Event, Materiality, SourceType


_MATERIALITY_RANK = {Materiality.LOW: 0, Materiality.MEDIUM: 1, Materiality.HIGH: 2}


def compose_memo_body(title: str, *, cited_events: list[Event]) -> str:
    """Top-level entry point. Takes the memo title + every cited event and
    returns the full body markdown.

    Sections, in render order:
      1. Executive Summary  — auto-line: N events, sources, companies,
         date range, peak materiality.
      2. Thesis             — analyst-owned. We leave a clear TODO marker.
      3. Key Evidence       — one bullet per cited event, sorted newest
         first, with source link, rationale, and a source-specific snippet
         (CT.gov diff or SEC excerpt).
      4. Risks              — auto-categorised stubs based on event types.
      5. Open Questions     — analyst-owned, prompted.
      6. Source Appendix    — table of every cited event with a clickable
         source URL when one exists.
    """
    clean_title = title.strip() or "Research Memo"
    lines = [f"# {clean_title}", ""]
    lines.extend(_executive_summary_lines(cited_events))
    lines.extend(_thesis_lines(cited_events))
    lines.extend(_key_evidence_lines(cited_events))
    lines.extend(_risks_lines(cited_events))
    lines.extend(_open_questions_lines())
    lines.extend(_source_appendix_lines(cited_events))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Section composers
# --------------------------------------------------------------------------- #


def _executive_summary_lines(events: list[Event]) -> list[str]:
    """One-line summary an analyst can scan in 2 seconds.

    Pulls the sources touched, the companies covered, the date window, and
    the peak materiality bucket. Empty case is labelled so an analyst
    creating a blank memo sees a prompt, not a void.
    """
    out = ["## Executive Summary", ""]
    if not events:
        out.append(
            "_No deterministic events selected. Add citations from research "
            "search, or write your thesis below._"
        )
        out.append("")
        return out

    sources = sorted({e.source_type.value for e in events})
    companies = sorted({(e.company.ticker or e.company.name) for e in events if e.company})
    dates = [e.source_published_at or e.detected_at for e in events]
    peak = _peak_materiality(events)
    out.append(
        f"- {len(events)} cited event{'s' if len(events) != 1 else ''} across "
        f"{', '.join(sources)} "
        f"for {', '.join(companies) if companies else '—'} "
        f"between {_date_str(min(dates))} and {_date_str(max(dates))}."
    )
    out.append(f"- Peak materiality: **{peak.upper()}**.")
    out.append("")
    return out


def _thesis_lines(events: list[Event]) -> list[str]:
    """Analyst-owned section. We don't write the thesis — we mark the spot."""
    out = ["## Thesis", ""]
    if events:
        out.append(
            "<!-- analyst: write your thesis here. "
            "Cite events with [link to /events/<id>]. -->"
        )
        out.append("")
        out.append(
            "_Analyst to draft. The cited evidence below should anchor any claim made._"
        )
    else:
        out.append("_Analyst to draft._")
    out.append("")
    return out


def _key_evidence_lines(events: list[Event]) -> list[str]:
    """One bullet per cited event, newest first.

    Each bullet carries the deterministic rationale (why the rules engine
    flagged this event) and a source-specific snippet — a CT.gov field
    diff or the most relevant SEC excerpt — so the analyst sees *what
    actually changed* without leaving the memo.
    """
    out = ["## Key Evidence", ""]
    if not events:
        out.append("_No citations yet — go to research search and tick the relevant events._")
        out.append("")
        return out
    for event in sorted(
        events,
        key=lambda e: e.source_published_at or e.detected_at,
        reverse=True,
    ):
        date_str = _date_str(event.source_published_at or event.detected_at)
        ticker = (event.company.ticker if event.company else None) or "?"
        rationale = (event.rationale or event.summary or "").strip()
        out.append(
            f"- **{date_str}** · `{event.source_type.value}` · "
            f"[{event.title}](/events/{event.id}) — {ticker}"
        )
        if rationale:
            out.append(f"  > {rationale}")
        snippet = _event_snippet(event)
        if snippet:
            out.append(f"  > {snippet}")
    out.append("")
    return out


def _risks_lines(events: list[Event]) -> list[str]:
    """Heuristic risk-category stubs.

    We don't claim to know the risk — we list the *categories* the cited
    events imply (Clinical / Regulatory) so the analyst doesn't forget
    to address them. Empty-case falls back to a generic checklist.
    """
    out = ["## Risks", ""]
    seen_categories: set[str] = set()
    for event in events:
        cat = _risk_category(event)
        if cat and cat not in seen_categories:
            seen_categories.add(cat)
            out.append(
                f"- [ ] **{cat}** risk implied by "
                f"[{event.title}](/events/{event.id}) — analyst to expand."
            )
    if not seen_categories:
        out.append("- [ ] Clinical risk: ")
        out.append("- [ ] Regulatory risk: ")
        out.append("- [ ] Financing / timing risk: ")
    out.append("")
    return out


def _open_questions_lines() -> list[str]:
    """Three durable prompts that survive every memo type."""
    return [
        "## Open Questions",
        "",
        "- [ ] What would change this view? (Disconfirming evidence to watch.)",
        "- [ ] Next catalyst date(s) and what we expect to see.",
        "- [ ] Competitive / read-across implications.",
        "",
    ]


def _source_appendix_lines(events: list[Event]) -> list[str]:
    """Compliance-ready footnote table. One row per cited event with a
    clickable source URL where available."""
    out = ["## Source Appendix", ""]
    if not events:
        out.append("_No sources cited yet._")
        out.append("")
        return out
    out.append("| Date | Source | External ID | Title | Link |")
    out.append("| --- | --- | --- | --- | --- |")
    for event in sorted(
        events,
        key=lambda e: e.source_published_at or e.detected_at,
        reverse=True,
    ):
        date_str = _date_str(event.source_published_at or event.detected_at)
        ev = event.evidence or {}
        link = _citation_url(ev) or ""
        link_md = f"[source]({link})" if link else "—"
        title_clean = event.title.replace("|", "\\|")
        out.append(
            f"| {date_str} | `{event.source_type.value}` | `{event.external_id}` | "
            f"{title_clean} | {link_md} |"
        )
    out.append("")
    return out


# --------------------------------------------------------------------------- #
# Snippet + classifier helpers
# --------------------------------------------------------------------------- #


def _event_snippet(event: Event) -> str | None:
    """Pull a short evidence snippet appropriate for the event's source.

    CT.gov diff events → ``field: old → new``.
    SEC events        → the first matched excerpt (capped at 240 chars).

    Falls back to a list of matched asset names if no excerpt survived.
    Returns ``None`` when no snippet is meaningful — the caller skips the
    blockquote line instead of emitting an empty one.
    """
    ev = event.evidence or {}
    if event.source_type == SourceType.CTGOV:
        changes = ev.get("changes") or []
        if changes:
            head = changes[0]
            field = head.get("field", "?")
            old = head.get("old")
            new = head.get("new")
            return f"CT.gov change · `{field}`: {old!r} → {new!r}"
        return None
    if event.source_type == SourceType.SEC_EDGAR:
        excerpts = ev.get("excerpts") or []
        if excerpts:
            head = excerpts[0]
            text = (head.get("excerpt") or "").strip()
            if text:
                return text if len(text) <= 240 else text[:237] + "..."
        matched_assets = ev.get("matched_assets") or []
        if matched_assets:
            return f"Asset hit(s): {', '.join(matched_assets)}"
    return None


def _risk_category(event: Event) -> str | None:
    """Map event type → top-level risk category for the memo stub."""
    et = event.event_type.value
    if "trial" in et or "registry" in et:
        return "Clinical"
    if "regulatory" in et or "fda" in et or "filing" in et:
        return "Regulatory"
    return None


def _peak_materiality(events: list[Event]) -> str:
    rank = max(_MATERIALITY_RANK[e.materiality] for e in events)
    for m, r in _MATERIALITY_RANK.items():
        if r == rank:
            return m.value
    return "unknown"


def _date_str(dt: datetime | None) -> str:
    return dt.date().isoformat() if dt is not None else "—"


def _citation_url(evidence: dict) -> str | None:
    """Pick the best clickable source URL from an event's evidence payload.

    Different sources persist different URL fields; we check in priority
    order so a CT.gov event surfaces clinicaltrials.gov and a SEC event
    surfaces the EDGAR filing landing page.
    """
    for key in ("ctgov_url", "primary_document_url", "filing_landing_url"):
        if evidence.get(key):
            return evidence[key]
    return None
