# Litigation Tracker For Undergraduate Technology Law

[![Production Pipeline](https://github.com/taherezm/litigationtracker/actions/workflows/scheduled_update.yml/badge.svg?branch=main)](https://github.com/taherezm/litigationtracker/actions/workflows/scheduled_update.yml?query=branch%3Amain)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-blue.svg)](https://www.python.org/)

Automated litigation data pipeline for Undergraduate Technology Law at IU. The system discovers federal cases involving artificial intelligence and intellectual property, monitors docket activity through CourtListener, summarizes new entries with legal-precision guardrails, and publishes normalized JSON data to the static website served from `taherezm/undergradtechlaw`.

Live tracker: [undergradtechlaw.org/tools/litigation-tracker](https://www.undergradtechlaw.org/tools/litigation-tracker/).

## Glance

- Source repository: `taherezm/litigationtracker`
- Public site repository: `taherezm/undergradtechlaw`
- Public data path: `tools/litigation-tracker/cases.json` and `tools/litigation-tracker/updates.json`
- Docket checks are scheduled at 01:17 and 13:17 UTC. Discovery runs at 18:47 UTC each day.
- Pipeline: run one quota-isolated phase, validate JSON, publish progress, then enforce discovery freshness
- Cost controls: discovery classifies at most 5 candidates per pass and automatically runs up to 20 passes or 45 minutes per job; docket summaries are capped at 100 new entries per pass, with up to 2 passes per job
- Publication rule: unsummarized or placeholder docket activity is not allowed into public JSON

## Current Public Version

The public tracker is the static UI in `taherezm/undergradtechlaw` at `tools/litigation-tracker/`. This repository owns the canonical data and automation; each workflow run that reaches publication copies `data/cases.json` and `data/updates.json` into the site repo. Publication precedes the strict discovery-freshness check, so a run can publish valid progress and still end red when an incomplete discovery sweep has aged beyond its grace window. The browser page renders case counts, court counts, significant-ruling totals, and `Latest Activity` from the newest qualifying case activity. Per-case docket checkpoints remain in the canonical data for resumable polling but are not shown as a public statistic.

Daily docket polling and discovery run in separate rolling-hour quota windows. Per-case checkpoints, a discovery cursor that preserves query/page progress, durable pending classifier candidates, and a persisted request ledger let interrupted or budget-limited work continue without restarting a sweep. A successful run does not guarantee a visible activity change: new cards or entries appear only when qualifying cases or docket activity are found.

### Verified Production Snapshot — July 22, 2026

- The bounded discovery runner shipped in [PR #5](https://github.com/taherezm/litigationtracker/pull/5). Its [production verification run](https://github.com/taherezm/litigationtracker/actions/runs/29892410696) completed four automatic passes, reached the current UTC date, published both repositories, and passed the strict discovery-freshness gate.
- Canonical and live data contain 44 tracked cases and 764 activity records. Discovery is complete through July 22 across all 36 queries; the latest qualifying docket activity is dated July 20.
- Forty-three existing dockets were checked through July 21. The case discovered on July 22 is eligible for its first poll in the next regular docket phase, scheduled for `13:17 UTC`; that normal handoff is distinct from discovery freshness.
- The live `cases.json` and `updates.json` matched the canonical repository byte-for-byte at verification, and the public tracker returned HTTP 200 with the current activity renderer.

This is a dated deployment snapshot; the live tracker and canonical JSON remain the source of truth after later scheduled runs. The badge above follows the latest completed workflow run on `main`, regardless of whether GitHub triggered it by cron or an operator triggered the same production workflow for recovery. Every trigger runs the same tests, publication checks, and strict discovery-freshness gate. Filtering the badge to `event=schedule` can leave it displaying an obsolete pre-fix result even after a newer green production run.

## What This Repository Owns

This repository is the data and automation layer. It does not render the public UI directly. Instead, it maintains the canonical tracker state in:

- `data/cases.json`: the case index consumed by the website.
- `data/updates.json`: recent docket activity keyed back to cases.
- `data/last_run.json`: scheduler and rate-limit state, resumable discovery cursor, durable pending candidates, counters, and rejected identity cache.
- `data/cl_request_log.json`: CourtListener request timestamps retained for roughly 24 hours so later passes and jobs share the same rolling-window budget.

The static site repository (`taherezm/undergradtechlaw`) owns the browser UI. The GitHub Actions workflow in this repository checks that repository out into a local `iptl-iu-site/` directory, pushes updated `cases.json` and `updates.json` into `tools/litigation-tracker/`, and lets GitHub Pages serve them as static assets. The public tracker page fetches those JSON files client-side.

## Code Guide

| Path | Responsibility |
|---|---|
| `.github/workflows/scheduled_update.yml` | Quota-isolated daily orchestration, validation, health enforcement, and publication to both repositories. |
| `scripts/cl_client.py` | Shared CourtListener HTTP client, rolling-window pacing, persisted request ledger, retries, and run-budget deferral. |
| `scripts/run_docket_update_passes.py` | Bounded update/summarize loop; aggregates per-pass results and stops on completion or client deferral. |
| `scripts/update_dockets.py` | Recent activity hints, direct reads, entry deduplication and per-case checkpoints. |
| `scripts/summarize.py` | Model-backed entry summaries, significance, posture/status updates, key rulings, and case-summary refresh. |
| `scripts/discover_cases.py` | Paginated CourtListener/RSS search, resumable query/page state, durable classification work, rejection cache, and case creation. |
| `scripts/run_discovery_passes.py` | Bounded automatic discovery drain; repeats resumable candidate-cap passes and stops on completion, quota/provider deferral, no progress, or job limits. |
| `scripts/briefs.py` | Structured briefs, record limits, historical regeneration and citation checks. |
| `scripts/evidence.py` | Source order, context selection, quote validation and conservative event classification. |
| `scripts/case_transfers.py` | Verifies whole-case transfers against the sending and receiving courts' docket entries. |
| `scripts/record_notes.json` | Docket-specific historical interpretations with source numbers and a fingerprint of the reviewed record. |
| `scripts/case_intelligence.py` | Deterministic case-card intelligence and public plain-language summaries. |
| `scripts/regenerate_case_summaries.py` | Maintenance-only regeneration of case intelligence from existing data; not part of the scheduled job. |
| `scripts/validate_tracker_data.py` | Publication guard for case/update shape, summaries, uniqueness, and pipeline warning state. |
| `scripts/validate_site_renderer.py` | Contract check between canonical JSON fields and the public tracker renderer. |
| `tests/` | Deterministic coverage for case intelligence, checkpoint persistence, discovery cursors, workflow contracts, health checks, and the CourtListener limiter. |

## Pipeline Overview

The tracker uses three ETL stages across two daily workflow runs:

1. `scripts/update_dockets.py`
   Rotates through tracked CourtListener dockets, reading selected cases from each case's own `docket_last_checked` checkpoint, appends new entries, and prepends recent activity records into `data/updates.json`. Run via `scripts/run_docket_update_passes.py`, which alternates docket and summarization passes.
2. `scripts/summarize.py`
   Summarizes new entries using earlier evidence and rebuilds briefs. Docket evidence controls tracking status. Claude has no authority to set it.
3. `scripts/discover_cases.py`
   Runs in a later quota window, searches every result page for new candidate cases, classifies AI/IP relevance, normalizes accepted candidates into case records, initializes `case_intelligence`, and writes them into `data/cases.json`. A persisted query/page/RSS cursor and durable pending candidates resume incomplete work; same-day reruns skip discovery only when no active cursor remains unless `FORCE_DISCOVERY` is set.
   The scheduled phase invokes it through `scripts/run_discovery_passes.py`, which automatically drains resumable five-candidate batches within explicit pass and wall-clock limits.

All CourtListener traffic from docket updates and discovery goes through `scripts/cl_client.py`. Each stage reads and writes JSON directly. Writes are atomic: data is serialized to a temporary sibling file and then moved into place with `Path.replace()`.

## Discovery

Discovery combines deterministic search heuristics with model-assisted legal relevance classification.

### Candidate Sources

`discover_cases.py` collects candidates from two sources:

- CourtListener RECAP search (`/api/rest/v4/search/` with `type=r`), sorted by search score.
- Courthouse News RSS (`https://www.courthousenews.com/feed/`) as a secondary signal when the feed text contains litigation terms and a docket number pattern.

The CourtListener query set is intentionally broad. It covers generative AI, training data, LLMs, right of publicity, image generation, software patent disputes, scraping, open-source licensing, biometric/privacy terms, blockchain/NFT issues, trade secret language, and other technology/IP indicators.

Three additional `caseName:` searches look for AI companies in case captions when little filing text is available. These searches use the same filing dates, docket deduplication and relevance checks as the keyword searches. A company name alone is insufficient for inclusion.

Each `discover_cases.py` pass stops after `DEFAULT_MAX_DISCOVERY_CANDIDATES = 5` candidates by default. The cap bounds one resumable batch and can be overridden with:

```bash
export MAX_DISCOVERY_CANDIDATES=20
```

The default per-pass cap bounds each child process and gives it a frequent durable checkpoint. Hitting it sets `discovery_candidate_cap_reached: true`, keeps the completed-discovery checkpoint fixed, and preserves the current query/page position. Successfully decided candidates become known or rejected; the automatic runner refetches that page, deduplicates those decisions, and drains the remaining hits before advancing. When an anchored sweep completes behind the current UTC date, the same job starts the next sweep instead of mistaking old coverage for current coverage. One scheduled job runs at most 20 passes or 2,700 seconds and then publishes the exact cursor for the next daily run. It stops sooner when coverage reaches today, on CourtListener deferral, classifier failure, any non-cap interruption, or no durable progress. If a child exceeds the wall-clock budget, its partial case/cursor files are rolled back while the request ledger is preserved. Only unresolved classifier attempts are copied into `pending_candidates`.

Every CourtListener query is paginated until its `next` URL is empty. The cursor records both the query index and the validated CourtListener `query_page_url`, so a rate limit resumes at the exact failed page instead of replaying the beginning of the query set. RSS search pagination is tracked separately in `rss_page_url`. Candidates whose classifier attempt fails are stored in `pending_candidates`; the next run retries the candidate payload itself rather than depending on search rankings or an expiring RSS item to surface it again.

### Search Window

Discovery uses `data/last_run.json` to decide the filing-date window:

- If fewer than five cases are already tracked, or no completed discovery checkpoint exists, it searches the last 90 days.
- Otherwise, it searches from `discovery_last_run_date`.

At the start of a sweep, discovery records both the prior checkpoint (`window_start`) and that day's upper coverage marker (`window_through`). CourtListener searches use those dates as lower and upper filing bounds while walking every page. If the sweep takes multiple runs or days, successful completion advances `discovery_last_run_date` to the anchored `window_through`, not the later wall-clock date. The next sweep therefore covers filings that arrived while catch-up was in progress without letting a changing result set destabilize saved page URLs.

### Deduplication and Rejection Cache

Candidate deduplication prefers CourtListener's stable docket primary key. A docket with CourtListener ID `12345678` has identity `id:12345678`; only records without an ID fall back to `court:<court>|docket:<normalized docket number>`. This prevents identical docket-number formats in different courts from collapsing together. Existing cases, pending candidates, and rejected candidates all use the same identity function.

Rejected dockets are kept because broad keyword searches repeatedly surface false positives. The cache is capped to the most recent 500 rejected docket keys:

```json
{
  "rejected_dockets": ["id:12345678"]
}
```

### Relevance Classification

The pipeline first attempts deterministic classification using term matching:

- AI terms: `artificial intelligence`, `generative`, `OpenAI`, `Anthropic`, `ChatGPT`, `LLM`, `machine learning`, `training data`, `stable diffusion`, `neural network`, etc.
- IP claim terms: copyright, patent, trade secret, DTSA, right of publicity, voice cloning, deepfake, DMCA 1202, trademark, and related statutory markers.

If the deterministic classifier cannot confidently mark a candidate relevant, the configured model provider is used as a legal classifier. The classifier is prompted to decide whether the case is primarily or substantially about intellectual property claims arising from or directly involving AI systems, AI-generated content, or AI training data. It must return strict JSON:

```json
{
  "relevant": true,
  "confidence": "high",
  "reason": "The dispute alleges copyright infringement based on model training data.",
  "claims": ["copyright infringement"]
}
```

Low-confidence or irrelevant results are rejected unless the deterministic fallback can independently identify both an AI signal and an IP claim signal. A transport error, malformed model response, or other transient classifier failure is not a rejection: the normalized candidate remains in `pending_candidates` for the next discovery run.

### Case Record Construction

Accepted candidates are normalized into public case records. Each record gets:

- stable slug ID derived from case name or docket number;
- caption, court, docket number, CourtListener docket ID, and CourtListener URL;
- filing date, parties, judges where available, claims, and status;
- default procedural posture (`Filed`);
- empty `key_rulings` and `docket_entries` arrays;
- structured `case_intelligence`;
- a public plain-language case summary.

Each card has a source-linked `brief`, a plain-language summary and a compatible `case_intelligence` record. A new case without docket descriptions displays the caption, filing metadata and a record limitation. Discovery labels alone do not establish legal claims.

## Docket Monitoring

`update_dockets.py` monitors every non-resolved case with a CourtListener docket ID, including stayed cases that may later return to active status:

```json
{
  "status": "active or stayed",
  "courtlistener_docket_id": "..."
}
```

With production batching disabled, each eligible case is polled through the shared CourtListener client:

```text
GET /api/rest/v4/docket-entries/
  docket=<courtlistener_docket_id>
  date_filed__gte=<case docket_last_checked - 2 days, or fallback>
  order_by=-entry_number
  page_size=50
```

Each case carries its own `docket_last_checked` checkpoint. When a case is fully checked in a run, its checkpoint advances to that day, even if the run is later rate-limited or capped while checking other cases. This makes progress permanent: a throttled run never causes the next run to refetch windows that already completed. The two-day overlap re-covers entries that are docketed late, and entry-number deduplication makes the overlap harmless.

Cases are processed stalest-checkpoint-first so repeated rate-limited runs rotate coverage across every open docket instead of starving the cases checked last. Cases without a valid checkpoint are seeded from the global `docket_last_run_date` before polling, so interrupted runs still persist a conservative per-case coverage floor. Newly discovered cases with no stored docket entries are polled from their filing date so the first docket update can backfill the initial case history.

Each docket update pass honors `MAX_SUMMARIES_PER_RUN`, which defaults to `100`. The scheduled job runs up to two passes, so a backlogged job can normally fetch and summarize up to 200 entries before deferring the remainder. The per-pass cap is enforced while paginating, so one backlogged docket cannot consume the whole job's API and summary budget, and it is applied before new entries are committed into the public data files so every newly accepted docket entry can be summarized in the same pass. If the cap interrupts a case, `docket_update_complete` is set to `false`, that case's checkpoint is not advanced, and overflow is retried on the next pass or daily run.

### CourtListener Request Budget

`scripts/cl_client.py` reads the account's sustained tier from `CL_REQUESTS_PER_MINUTE`, `CL_REQUESTS_PER_HOUR`, and `CL_REQUESTS_PER_DAY`. The workflow supplies optional repository variables; unset values fall back to `5 / 50 / 125`. Configure only limits shown on the token's signed-in [CourtListener API usage page](https://www.courtlistener.com/profile/api-usage/), not a temporary promotion. A safety margin of `1` makes the default effective caps `4 / 49 / 124`.

Before each request, the client consults `data/cl_request_log.json`, waits until a slot is available, records the send time, writes the refreshed ledger through temporary-file replacement, and prunes timestamps older than roughly 24 hours. The ledger is committed with `data/`, so sequential docket passes, discovery, and later workflow jobs share one view of quota already consumed by this pipeline.

Rolling-window waits, server `Retry-After` values, transport retries, and 5xx backoff must fit within `CL_TIME_BUDGET_SECONDS`. If a wait would exceed the remaining process budget, the client raises `RateLimitExceeded`; callers publish completed progress, preserve unfinished checkpoints, and defer the rest to a later daily run instead of sleeping indefinitely. The two scheduled phases are nominally separated by five and a half hours, so docket polls and paginated discovery queries normally avoid the same effective hourly window; the shared ledger still protects delayed or queued overlaps.

The two scheduled docket runs check the RECAP index for recent activity across monitored dockets in groups of 20. Each run makes direct reads for up to 28 dockets per pass. At most half the slots go first to recent activity or unfinished pages, with the remainder filled from the oldest direct checkpoints. An empty or unavailable search result never advances a case. Filing dates overlap by two days. The next scheduled job resumes unfinished work, including when a rate limit interrupts the batch.

With 112 monitored dockets this typically takes six index requests and 28 single-page reads per pass. Two normal passes a day plus 38 discovery queries use about 106 requests before pagination, retries and extra discovery lookups. The shared rolling ledger still controls all requests. A daily check is not a guarantee of a same-day direct read for every case. The RECAP index can lag or omit documentless entries.

The published website keeps the existing cards and Details control. The expanded card contains the interpretation, its limits, source text, activity dates and key rulings. An open, visible page revalidates the data every 15 minutes and on return after five minutes. A transient fetch failure retains the last successful view.

### Entry Deduplication

New entries are deduplicated by normalized `entry_number`. If CourtListener returns an entry number already present in the case's `docket_entries`, it is skipped.

Accepted entries are appended to the case during the run:

```json
{
  "entry_number": "42",
  "date": "2026-06-01",
  "raw_text": "ORDER granting motion...",
  "summary": null,
  "significance": null
}
```

At the same time, a recent-activity record is prepended to `data/updates.json`:

```json
{
  "case_id": "tesseract-systems-llc-v-soundhound-inc",
  "case_name": "Tesseract Systems LLC v. SoundHound, Inc.",
  "entry_date": "2026-06-01",
  "summary": null,
  "significance": null,
  "entry_number": "42",
  "logged_at": "2026-06-03T22:00:00Z"
}
```

Those `summary: null` values are an internal, same-run state only. `scripts/summarize.py` fills them before validation and publication. Validation blocks any unsummarized or placeholder docket activity from reaching the live tracker.

### Status and scope

The status field controls polling. `active` means keep checking, including when the outcome is uncertain. `stayed` records an explicit stay order and keeps polling. `resolved` requires affirmative docket-level closure evidence, and any unfinished pages still get fetched. The public label identifies a supported development. A party filing, settlement conference, partial dismissal, appellate remand or grant of a dismissal motion alone cannot close a case.

## Summarization and legal precision

Claude receives a caption, court, target entry and up to seven earlier docket descriptions. References to the motion, responses and hearing take priority. The input excludes generated narratives and present-day case state. Same-day context requires known, lower court entry numbers. CourtListener IDs used for unnumbered entries cannot establish ordering that day.

The model can supply one factual sentence and up to four exact source excerpts. The script rejects missing or mismatched citations, unsupported decision language and extra fields such as proposed holdings and status. One repair is allowed. Administrative activity, failures and rejected drafts fall back to labeled excerpts. Semantic accuracy still requires checking the docket. A matching quotation does not prove every implication of a paraphrase.

## Case briefs

The `brief` stores the development, its meaning, limits, source numbers, highlighted date, latest available date and record coverage. Each reference resolves to raw text inside that case. The associated page also links to the full CourtListener docket. These materials are docket descriptions. They can omit allegations, reasoning and entire filings.

For the December 12 snapshot, 108 AI-assisted historical interpretations are keyed by CourtListener docket ID and anchored to the dated entries used. The other eight cases have only metadata. A source change invalidates its note. Later substantive activity takes priority while earlier context stays separately dated. Regeneration never sends the historical collection to Claude. It preserves raw entries, identifiers, filing dates and polling checkpoints. Unmatched legacy updates are marked separately and excluded from briefs.

To regenerate locally with no API credentials, run

```bash
python scripts/regenerate_case_summaries.py
python scripts/validate_tracker_data.py
python -m unittest discover -s tests
```

The site renderer lives in `taherezm/undergradtechlaw` under `tools/litigation-tracker/index.html`. Coordinate both repositories at release. The pipeline validates the renderer before it copies the JSON data. If daily updates have moved ahead, keep the newer canonical data, rerun the local regeneration and copy that result to the site. Keep the current quota ledger and cursor files.

## Scheduler State

`data/last_run.json` tracks run state across phases. The shape is:

```json
{
  "cases_discovered": 0,
  "discovery_complete": false,
  "discovery_candidate_cap_reached": false,
  "discovery_phase": "queries",
  "discovery_incomplete_reason": "rate_limit",
  "discovery_incomplete_since": "YYYY-MM-DD",
  "discovery_queries_completed": 7,
  "discovery_queries_total": 36,
  "discovery_passes_run": 1,
  "max_discovery_passes_per_job": 20,
  "discovery_job_stop_reason": "rate_limit",
  "discovery_cursor": {
    "version": 1,
    "window_start": "YYYY-MM-DD",
    "window_through": "YYYY-MM-DD",
    "query_set_sha256": "...",
    "phase": "queries",
    "next_query_index": 7,
    "query_page_url": "",
    "pending_candidates": [],
    "rss_docket_numbers": [],
    "next_rss_index": 0,
    "rss_page_url": ""
  },
  "rejected_dockets": ["id:12345678"],
  "entries_updated": 0,
  "docket_update_complete": false,
  "courtlistener_rate_limited": true,
  "docket_entry_cap_reached": false,
  "summaries_generated": 0,
  "summaries_deferred": 0,
  "max_summaries_per_run": 100,
  "max_docket_update_passes": 2,
  "discovery_last_run_date": "YYYY-MM-DD",
  "docket_last_run_date": "YYYY-MM-DD",
  "last_run_date": "YYYY-MM-DD"
}
```

`discovery_passes_run`, `max_discovery_passes_per_job`, and `discovery_job_stop_reason` describe the outer automatic drain. They distinguish a completed current sweep from an expected bounded stop such as `rate_limit`, `classification`, `no_progress`, `time_budget`, or `pass_limit` without overwriting the source-level cursor reason.

`discovery_last_run_date` and `docket_last_run_date` advance independently. `discover_cases.py` advances its checkpoint only after every page of every query, all durable pending candidates, and every saved RSS lookup/page in the anchored sweep finish. A rate limit preserves the failed query or RSS page URL; a candidate cap preserves the current source cursor; a transient classifier failure leaves that candidate pending without caching it as rejected. Pending candidates consume the classification budget before new source candidates, appear first in classification order, and are removed only after a successful accept/reject decision. `docket_last_run_date` is the oldest valid per-case `docket_last_checked` checkpoint. `last_run_date` remains a legacy all-phases-complete checkpoint.

Each `pending_candidates` item retains the normalized `source`, raw CourtListener object, docket ID and number, caption, court, filing date, parties, and snippet. Identity is recalculated from those normalized fields when the cursor loads; a separately stored identity string is never trusted.

`courtlistener_rate_limited` describes the current run only. The docket runner clears it before docket work, and the standalone discovery job clears it before recording its own result.

`discovery_incomplete_since` starts on the first incomplete run and survives cursor resumes. The workflow publishes valid partial progress first, then runs the strict health check. It allows at most two days of completed-checkpoint age or incomplete-cycle age; after that grace window, the final health step turns the workflow red without discarding the saved cursor.

When `docket_entry_cap_reached` is `true`, the run hit the configured summary budget. Valid summarized entries still publish, and per-case checkpoints for fully checked cases still advance; only the interrupted and unreached cases retry from their prior checkpoints. The scheduled workflow runs multiple bounded docket/summarization passes before publication so a large backlog can clear in one job instead of waiting for the next scheduled run.

## Publication Flow

GitHub Actions runs the scheduled workflow on main twice a day for docket activity and once for new-case discovery. No manual dispatch is required. Queued runs check out the latest main so they resume from up-to-date checkpoints. The manual `mirror` option revalidates and publishes the current snapshot without polling external data providers.

The job runs on Ubuntu with Python 3.11:

1. Check out this pipeline repository.
2. Install Python dependencies from `requirements.txt`.
3. Run the deterministic unit and workflow-contract tests before any live API call.
4. Run the bounded docket or discovery phase. A manual `mirror` run skips both.
5. Validate generated tracker data in warning mode.
6. Commit any changed files in `data/` back to this repository.
7. Check out `taherezm/undergradtechlaw` using `IPTL_SITE_TOKEN`.
8. Validate the site tracker renderer contract, including the two distinct status-date labels.
9. Copy `data/cases.json` and `data/updates.json` into `iptl-iu-site/tools/litigation-tracker/`.
10. Commit and push changed tracker data to the site repository.
11. Enforce the two-day discovery-coverage and incomplete-cycle health window after publication.
12. A separate job [mirrors the published commit to Supabase](supabase/README.md) and compares all seven tables with the expected rows. It also runs if publication succeeded but the freshness gate failed.

Because the site repository is served by GitHub Pages from `main`, the copied JSON files become available to the public tracker after the site repo deploys.

## Operations

Use the scheduled workflow for routine updates. Manual `dockets` and `discovery` runs make live CourtListener and model-provider API calls. Select `mirror` to retry database publication without spending those quotas. All three options validate and publish data.

Avoid cancelling in-flight runs and avoid back-to-back manual dispatches. Cancellation before the pipeline-data commit loses that run's fetched progress while still spending CourtListener quota; cancellation after that commit can leave the site copy temporarily behind canonical data until the next queued run reconciles it.

Expected non-fatal warning states:

- CourtListener client deferral, a persistent server rate limit, or repeated request failure can leave `courtlistener_rate_limited: true`; valid fetched data still publishes, completed per-case checkpoints still advance, and the missed window is retried.
- The discovery candidate cap can leave `discovery_candidate_cap_reached: true`; the same scheduled job automatically runs more bounded passes while durable progress continues. If the job reaches its pass or time limit, valid classified cases still publish and the saved cursor resumes on the next daily run. Any transient classifier failures remain in `pending_candidates` and stop same-job retries.
- The per-pass summary cap can leave `docket_entry_cap_reached: true`; valid summarized data still publishes, and the workflow runs additional bounded passes before leaving overflow for the next daily run. CourtListener client deferral stops additional same-job passes so the workflow does not repeatedly call a constrained API.
- CourtListener or classifier failures can leave `discovery_complete: false`; discovery resumes from the saved query/page/RSS cursor, durable pending candidates, and anchored filing window.
- Discovery coverage and incomplete-cycle age are warning-only for two days. Valid partial progress is published first; persistent staleness then fails the final health step so the scheduled-workflow badge cannot remain green indefinitely.

Routine maintenance checklist:

1. Confirm the GitHub Actions workflow is active.
2. Confirm repository secrets exist: `COURTLISTENER_API_KEY`, `ANTHROPIC_API_KEY`, `LEGAL_AI_MODEL`, and `IPTL_SITE_TOKEN`.
3. Keep `MAX_SUMMARIES_PER_RUN` at `100` unless cost, timeout, or backlog data justifies a change.
4. Run `python scripts/validate_tracker_data.py` before committing hand-edited data.
5. Check the site renderer contract before changing the public tracker HTML.

## Validation

Two validation scripts protect the publication path.

### `scripts/validate_tracker_data.py`

This validates the generated JSON before it is published:

- `cases.json` must be a list.
- `updates.json` must be a list.
- case IDs must exist and be unique.
- docket numbers cannot be duplicated within the same court.
- case summaries, docket-entry summaries, update summaries, and key-ruling summaries cannot repeat the same sentence block.
- placeholder summaries such as "no docket entry text" cannot leak into public data.
- every case must have a reproducible `brief`, `case_intelligence` and a non-empty `plain_language_summary`. The validator checks source references, status, provenance and Claude quotes against docket text.
- case summaries cannot contain old boilerplate such as "The tracker is monitoring" or generic catch-all phrases about "AI systems, model outputs, or training data."
- low-confidence intelligence must explain what information is missing.
- stayed cases must mention the stay in `current_posture` or `plain_language_summary`.
- summary fingerprints cannot collapse into effectively identical non-fallback prose across many cases.
- `--enforce-pipeline-freshness` fails when the last completed discovery checkpoint or an incomplete cycle exceeds `MAX_DISCOVERY_STALENESS_DAYS`; the workflow invokes it only after publishing valid progress.

### `scripts/validate_site_renderer.py`

This validates that the site repository still contains the expected tracker renderer contract before data is copied into it. It checks for required snippets such as:

- `renderBrief(item)` and the uncertainty section
- `entry.raw_text` and citation controls
- `Activity Dates`
- `renderActivityDays(activityDays)`
- `publicEntryText(entry)`
- `Latest Activity`
- `latestActivityDate(state.cases)`

It also blocks stale renderer text such as:

- `Case Timeline`
- `Summary pending.`

This prevents the pipeline from publishing data into a site template that no longer matches the expected public tracker behavior. Validation reports every missing or forbidden snippet in one run so site drift is diagnosable without repeatedly fixing the first reported mismatch.

## Data Model

The site reads the published JSON. The [SQLite snapshot](sqlite/README.md) and [Supabase PostgreSQL mirror](supabase/README.md) both derive seven tables from `data/cases.json`. Build a local copy with `python -m scripts.db.build_sqlite` or validate the rows offline with `python -m scripts.db.sync_supabase --dry-run --strict`.

Ibrahim Nazer contributed the database model and SQLite design. Taila Iwase contributed the Supabase mirror, reconciliation safeguards and database tests.

### Case Object

- `brief` contains the source-linked reading and its limits.

`data/cases.json` is the canonical case index. Each object contains:

- `id`: stable slug used by the front end.
- `name`: case caption.
- `court` and `court_full`: CourtListener court identifiers/names.
- `docket_number`: federal docket number.
- `courtlistener_docket_id`: CourtListener docket primary key.
- `date_filed`: filing date where available.
- `claims`: normalized claim labels.
- `legal_theories`: currently reserved for richer doctrinal tagging.
- `status`: `active`, `stayed`, or `resolved`.
- `procedural_posture`: normalized litigation stage.
- `parties`: parsed plaintiff/defendant names.
- `judges`: judge names where available.
- `key_rulings`: significant rulings extracted from docket activity.
- `docket_entries`: tracked docket entries.
- `case_intelligence`: structured source for the public case-card summary.
- `plain_language_summary`: public case summary.
- `source`: currently `courtlistener`.
- `courtlistener_url`: source link for provenance.
- `last_updated`: last pipeline update date.
- `discovered_date`: discovery date.

### Court transfers and Open Cases

The optional `case_transfer` on a sending docket contains the receiving
CourtListener ID (`to_docket_id`) and the entry numbers on the sending
(`order_entry`) and receiving (`receipt_entry`) dockets. Regeneration and
summarization rebuild these links from the raw entries. Validation checks them
again before publication.

The sending court must order a transfer of the civil action to the destination
district. The receiving clerk's transfer notice must cite the exact originating
district and full docket number. A link to a transferred copy must agree with
the receiving ID. Ambiguous transfers, MDL associations alone and ancillary
subpoena proceedings stay separate.

Open Cases uses the last receiving docket's status for each verified chain.
Only `resolved` is excluded. All dockets retain their individual histories,
statuses, source links and polling checkpoints.

### Docket Entry Object

- `summary_method` is `excerpt` or `claude`. Claude summaries also have exact `sources`.

Each `docket_entries` item stores:

- `entry_number`
- `date`
- `raw_text`
- `summary`
- `significance`

`raw_text` is retained in the pipeline data because summarization and validation need source text. The public renderer controls what is exposed to users.

### Update Object

`data/updates.json` powers the recent activity feed. Each item stores:

- `case_id`
- `case_name`
- `entry_date`
- `summary`
- `significance`
- `entry_number`
- `logged_at`

Updates are prepended newest-first when docket entries are discovered.

## Reliability Characteristics

The pipeline is designed to be idempotent and safe to re-run:

- known CourtListener docket identities are skipped during discovery (`id:<CourtListener id>` when available);
- rejected false-positive candidates are cached by the same stable identity;
- discovery query/page and RSS page positions are persisted with an anchored filing window and query-set hash;
- normalized candidates that encounter transient classifier failures remain durable across runs and consume classification budget before newly fetched candidates;
- docket entries are deduplicated by entry number;
- JSON writes are atomic;
- CourtListener requests share a persisted 24-hour rolling ledger, use tier-aware pacing and bounded retry/backoff, and honor `Retry-After` when it fits the remaining process budget;
- missing CourtListener credentials or authentication failures stop the run; the client never falls back to unauthenticated requests;
- model-provider requests use bounded retries;
- `MAX_DISCOVERY_CANDIDATES` caps each candidate-classification pass, while `MAX_DISCOVERY_PASSES_PER_JOB` and `MAX_DISCOVERY_JOB_SECONDS` bound the scheduled automatic drain; candidate-cap stops retain the exact query or RSS cursor for refetch-and-deduplicate processing;
- `MAX_SUMMARIES_PER_RUN` caps each model-backed docket-summary pass, and `MAX_DOCKET_UPDATE_PASSES` bounds how many catch-up passes the workflow runs before publication or CourtListener client deferral;
- malformed summary output falls back to deterministic text; transient relevance-classifier failures remain retryable in the cursor and are never cached as rejected;
- discovery failures or incomplete docket polling prevent the affected phase checkpoint from advancing.

## Configuration

Required GitHub Actions secrets:

- `COURTLISTENER_API_KEY`: CourtListener API token used for search and docket-entry polling.
- `ANTHROPIC_API_KEY`: Anthropic API key used for relevance classification and docket-entry summarization.
- `LEGAL_AI_MODEL`: model identifier used for relevance classification and docket-entry summarization. Keep this value in GitHub secrets rather than committing it to source.
- `IPTL_SITE_TOKEN`: GitHub token with permission to push tracker data into `taherezm/undergradtechlaw`.

Optional environment variables:

- `CL_REQUESTS_PER_MINUTE`: CourtListener minute-window sustained tier limit. Defaults to `5`; set a repository variable only when the signed-in API usage page shows a different sustained limit.
- `CL_REQUESTS_PER_HOUR`: CourtListener hour-window tier limit. Defaults to `50`.
- `CL_REQUESTS_PER_DAY`: CourtListener day-window tier limit. Defaults to `125`.
- `CL_SAFETY_MARGIN`: requests reserved from each rolling window. Defaults to `1`, making the default effective caps `4 / 49 / 124`.
- `CL_TIME_BUDGET_SECONDS`: per-process wall-clock budget for CourtListener waits and backoff. Defaults to `1500`.
- `CL_REQUEST_LOG_PATH`: persisted rolling-ledger path. Defaults to `data/cl_request_log.json`.
- MAX_DIRECT_DOCKETS limits direct checks in a pass. The production workflow sets 28. Unset it for a full local sweep subject to the shared API limits.
- `MAX_DISCOVERY_CANDIDATES`: maximum number of discovery candidates to classify per pass. Defaults to `5` and is explicitly fixed at `5` in GitHub Actions.
- `MAX_DISCOVERY_PASSES_PER_JOB`: maximum resumable discovery passes per workflow job. Defaults to `20`.
- `MAX_DISCOVERY_JOB_SECONDS`: discovery runner wall-clock budget before publishing its cursor. Defaults to `2700` (45 minutes).
- `MAX_DISCOVERY_STALENESS_DAYS`: completed-coverage and incomplete-cycle grace window used by the post-publication health check. Defaults to `2`.
- `MAX_SUMMARIES_PER_RUN`: maximum number of new docket-entry summaries to generate per pass. Defaults to `100`.
- `MAX_DOCKET_UPDATE_PASSES`: maximum number of docket-update/summarization passes per workflow job. Defaults to `2` in GitHub Actions.
- `FORCE_DISCOVERY`: set to `1`, `true`, or `yes` to force discovery when the completed checkpoint is already today; an active cursor always resumes without this flag.
- `RESET_COURTLISTENER_RATE_LIMIT_STATE`: clears the prior run-level rate-limit flag for a standalone discovery phase. The workflow sets this automatically.

## Local Development

Create a virtual environment and install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Run the deterministic regression suite:

```bash
python -m unittest discover -s tests -v
```

Run the production-equivalent pipeline order locally. These commands use live CourtListener and Anthropic credentials, consume quota/spend, and rewrite canonical files in `data/`:

```bash
export COURTLISTENER_API_KEY=...
export ANTHROPIC_API_KEY=...
export LEGAL_AI_MODEL=...

python scripts/run_docket_update_passes.py
python scripts/run_discovery_passes.py
python scripts/validate_tracker_data.py
```

For production-equivalent ordering, run `scripts/run_docket_update_passes.py` before `scripts/run_discovery_passes.py`. The scheduled workflow targets different rolling-hour quota windows with two docket batches and a separate discovery job each day, while the shared ledger handles delays or queued overlaps. `scripts/discover_cases.py`, `scripts/update_dockets.py`, and `scripts/summarize.py` remain available for targeted local debugging, but the two pass runners are the normal production entrypoints.

Validate the site renderer contract against a local checkout of the site repository:

```bash
python scripts/validate_site_renderer.py /path/to/undergradtechlaw/tools/litigation-tracker/index.html
```

Use `scripts/regenerate_case_summaries.py` only for an intentional maintenance/backfill pass over existing data; it is not part of the scheduled workflow. On environments where the interpreter is named `python3`, substitute `python3` in the commands above.

The generated JSON files in `data/` should be committed only when intentionally updating tracker state. If you are testing classifier behavior, use a small `MAX_DISCOVERY_CANDIDATES` value to avoid unnecessary API calls.

## Public Data Caveat

The tracker is an automated research aid. It is not legal advice, and docket summaries should be treated as public-facing abstracts of docket activity, not as authoritative statements of liability, merits, or procedural rights. The source of record remains the court docket and underlying filings.

## License

This project is licensed under the [Apache License 2.0](LICENSE).
