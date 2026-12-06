# Greysearch report site — full redesign (approved by owner 2026-11-30)

## Scope

Every run of the greysearch engine (MCP tools + one-shot CLI; no server,
portal, or catalog of past searches ever) publishes a LOCAL, static,
multi-page report website from the captured data. Nothing outside this
spec. No divergence: content must be relevant to the search topic only.

## Root causes being fixed (systematic-debugging Phase 1 evidence)

1. **Broken menu links**: `_anchor()` embeds literal `"` characters, so
   category links render as `<a href="#sec-"19f...""` with no resolvable
   target. All category navigation has been dead since the first build.
2. **Off-topic prose (.FR domains, jobs)**: generic phase scaffolding runs
   business-shaped phases (jobs/pay/learning/local) on every topic, and
   the capture gate let junk pages into the manifest; the composer wrote
   up whatever facts existed.
3. **Media not incorporated** into the reading flow (strip at the bottom
   only), page not beautified, no audio treatment.
4. **No hidden backend for the tool**: structured data existed but was not
   organized per-page for fast MCP parsing.

## Design

### 1. Relevance core (new module `relevance_model.py`)

- Deterministic prefilter: topic tokens vs. item text, host-based rules,
  garbage refusals — cheap, runs on everything.
- LOCAL LLM pass (owner directive 2026-11-30): a small local model
  (`/home/grey/.greymini/models/qwen3.5-2b-abliterated.gguf`, 1.2 GB,
  CPU-only via llama-server, `-ngl 0`, transient port 11777, started and
  killed by the publisher itself) judges every fact, media item, and
  candidate section title: RELEVANT / IRRELEVANT to the search topic.
  Batched, `think:false`, tiny `num_predict`. If the model or its server
  cannot run, the pass degrades to deterministic-only and says so
  honestly — nothing invented.
- Verdicts persist in `data/relevance.json` (the tool reads it; the user
  never sees it). Sections whose facts/media are all irrelevant are not
  published.

### 2. Topic-conditioned phases (engine)

`design_job()` decides the phase set at plan time and stores it in
`data/job.json`: research-shaped topics get research phases; business
topics add jobs/pay/local. Jobs/pay/learning/local never run for topics
they do not fit. Facts still captured off-topic by a running phase are
dropped at the relevance pass, never published.

### 3. Page shape (the site)

- ≥10 pages per report, each a MEANINGFUL subcategory of the topic,
  named in words the reader would use; pages are NEVER numbered, in
  titles, slugs, or anywhere — and the subsection symbol (§) remains
  banned everywhere, always, even for law.
- The topic's own shape drives subcategories (from `data/job.json`):
  an A/B image-judging topic gets pages like "What pairwise judging is",
  "How calibration maps scores", "The judge models compared", "Where
  sources disagree" — a business topic gets its own shape. P01 emits the
  outline before searches run; no filler sections exist.
- `index.html` opens site: overview prose + named chapters + media
  highlights. Each chapter page: its prose, THEN its own matched media
  woven inline (images as squares; video cards; audio with an inline
  audio element where an audio_src exists), then its OSINT rows
  (square avatars), then sources.
- One theme (85035 tokens, automatic dark), beautified: consistent
  headers, cards, figure frames, spacing. The publisher does the whole
  build in one pass — no manual steps.

### 4. Hidden backend (`data/`, user never sees)

For the MCP/tool lane: per-chapter json (`data/pages/*.json`: page slug,
title, facts with sources, media with local thumb paths, verdict
reasons), plus `facts.jsonl`, `entities.json`, `media.json`,
`relevance.json`, `report.json`. One directory read gives the coding
model everything; no prose parsing.

### 5. Invariants (the regression gate, `verify_report.py`)

After every build the gate asserts and fails loudly: site has ≥10 pages;
no `.md` anywhere in the report dir; every menu href resolves to an id
or page; zero P-codes, zero subsection symbols, no phase numbering
anywhere user-visible; zero owner name; zero refusal/metatalk; every
shown thumbnail is a local file; squares render; audio/video items have
their elements; backend files parse. Verified visually once per change
by rendering the pages and reading them.

## Out of scope

Restart of the other sessions' long-lived MCP servers (owner's timing),
old historical artifacts in guides/, any server/listener on this machine,
any catalog of previous searches.
