# Readout — analyst-first biotech research tool

A curated portfolio excerpt. **Not the full source.** Three files + a short
write-up, sized so a reviewer can assess in under five minutes.

> 90-second walkthrough: _add Loom URL here before sending_

---

## What it does

Watchlist-based intelligence for U.S.-listed clinical-stage biotechs.
Readout ingests ClinicalTrials.gov v2 and SEC EDGAR (8-K / 6-K),
deterministically scores every change for materiality, clusters related
events from different sources into a single news arc, and narrates each
cluster with an LLM that **can only cite already-detected events**.

The end product is a research workflow where:

- Every alert points at a specific, persisted piece of source evidence
  (a CT.gov field diff, a SEC excerpt with the matched keyword).
- The materiality score is a sum of explainable signal weights, not a
  black-box model output. An analyst can audit every point.
- The LLM never decides whether an event matters. Rules detect events;
  the LLM narrates clusters with UUID-cited evidence references.
  Hallucination surface is zero by construction.
- A memo is one click away from any cluster or evidence selection, and
  its body opens already populated with a citation-cited Key Evidence
  section, source-specific snippets, and a Source Appendix table.

The user is a biotech equity analyst. The product is built for the
analyst's workflow — not engineering's, not research-platform-vendor's.

---

## Why it's different from existing tools

| Incumbent | Gap Readout addresses |
| --- | --- |
| Bloomberg / FactSet | Horizontal terminal. Clinical-stage biotech is 1% of workflows; pricing reflects that. |
| Evaluate / Citeline | Priced for biotech business development ($60k+/seat/yr). Memo-grade evidence trails are not first-class. |
| Generic LLM research tools (AlphaSense AI, ChatGPT, Glean) | Hallucinate. Buy-side compliance won't surface non-cited claims to a PM. |

Readout's bet: **citation discipline is the buying criterion**, not a
feature. Built that invariant in from the ORM up.

---

## The three load-bearing files

Each file in `code/` is the actual source from the (private) Readout
codebase, with imports preserved so you can see how it fits the larger
system. They're for reading, not executing.

### [`code/materiality.py`](code/materiality.py)

The unified 0–100 materiality scorer used across every source. The
scoring contract:

- **Signals** are atomic, weighted observations (`status changed to
  TERMINATED` → 35, `asset 'EB05' mentioned in 8-K item 8.01` → 30,
  …). Source-specific scorers emit a list of signals; the engine sums
  them deterministically.
- **Buckets**: `1–39` LOW, `40–69` MEDIUM, `70+` HIGH. Below 1 means
  *don't emit an event* — most CT.gov field churn is noise.
- **Audit shape**: every event persists the full signal breakdown into
  `event.evidence['materiality']`, so the event detail page shows a
  table of `kind / signal / weight` rows that sum to the displayed
  score.

This is what makes the system **auditable**: an analyst can look at any
HIGH-materiality alert and see exactly which rules fired, with what
weights. No statistical model in the loop.

### [`code/llm_evidence.py`](code/llm_evidence.py)

The citation contract for LLM narration. Three responsibilities:

- **`build_cluster_evidence`** trims a cluster + its member events into
  the smallest canonical payload that contains every fact the LLM is
  permitted to cite. Source-specific fields (CT.gov diff changes, SEC
  matched-asset/keyword excerpts) are included; everything else is
  stripped so the model can't hallucinate a fact that isn't in the
  payload.
- **`canonical_json`** dumps the payload with sorted keys and stable
  separators so the same evidence always serializes byte-identically.
- **`evidence_hash`** is the SHA-256 of that JSON. It's the cache key
  for the persisted `LlmNarrative` — re-running the narrator on
  unchanged evidence is a pure cache hit, no API call.

The downstream prompt template tells the model: "Each evidence_used
ref's `event_id` must match an exact UUID in the events list, and
`quoted_phrase` must be an exact substring of one of the supplied
excerpts." Combined with structured output via `messages.parse()`,
this means a malformed citation crashes Pydantic validation rather
than landing in a memo.

### [`code/memo_composer.py`](code/memo_composer.py)

How a list of cited events becomes a memo body. The earlier version
emitted bare section headings (`## Executive Summary`, `## Thesis`,
etc.) and analysts saw a blank page. This composer:

- **Pre-fills the evidence-grounded sections** — Executive Summary
  auto-line (N events across {sources} for {companies} between
  {min_date}–{max_date}, peak materiality), Key Evidence bullets sorted
  newest-first with source link + deterministic rationale + a
  source-specific snippet (CT.gov field diff or SEC excerpt), Source
  Appendix table with clickable URLs.
- **Leaves the analyst-owned sections as labelled prompts** — Thesis
  carries a TODO marker, Risks lists the *categories* implied by the
  cited events without claiming to know the risk, Open Questions are
  three durable prompts the analyst should always answer.

The line between data and judgment is visible on the page.

---

## Stack

- **Backend**: Python 3.11 · FastAPI · SQLAlchemy 2 · Alembic · Pydantic
- **Frontend**: server-rendered Jinja templates + htmx + python-markdown
- **LLM**: Anthropic SDK (`messages.parse()` for structured output,
  prompt caching on the system prompt, evidence-hash cache on every
  narration)
- **Sources today**: ClinicalTrials.gov v2 (REST), SEC EDGAR submissions
  + filing index + document HTML→text via BeautifulSoup
- **Tests**: 332 passing, fully offline (every external HTTP call is
  mocked via respx)
- **Lines of code**: ~12k Python, ~3k Jinja templates

---

## Screenshots

_(Add four screenshots from your local instance before sharing.)_

1. **`screenshots/01_company_feed.png`** — `/companies/<ticker>` showing
   the embedded activity feed with the asset chip on a SEC filing.
2. **`screenshots/02_materiality_breakdown.png`** — `/events/<id>` with
   the signal-weights table summing to a HIGH-bucket score.
3. **`screenshots/03_llm_narrative.png`** — `/clusters/<id>` showing the
   LLM narrative card with the `evidence_used` UUID references.
4. **`screenshots/04_memo_body.png`** — `/app/memos/<id>` with the
   rendered Key Evidence section + Source Appendix.

---

## Status

Working prototype. ~30 companies seeded, ~150 events ingested, ~20
memos drafted in real evaluation. Roadmap (not in this excerpt):
openFDA Drugs@FDA, FDA Advisory Committee calendar, daily digest email,
analyst-facing alerts.

---

## License

Source-available for review purposes only. Not licensed for
redistribution, derivative works, or commercial use. See `LICENSE`.
