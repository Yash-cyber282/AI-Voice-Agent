# Shramii Voice AI Agent

An evening-before calling and scheduling simulator for a home-appliance repair
service. A three-agent LangGraph (Calling, Detail, Decision) calls tomorrow's
customers one at a time in Hindi, English or Hinglish, saves every response
(including no answer and wrong keys), books or releases slots, answers grounded
FAQs, raises one-line human handoffs and pauses once at the end for a
dispatcher to clear every open case.

**Core principle:** the model reads language; plain Python makes decisions.
Keys, routing, guard rules, slot placement, handoff reasons and scheduling are
deterministic code. Gemini (or the offline fake model) is used only for
structured language extraction and FAQ wording.

## What is in the box

| Area | Where |
|---|---|
| FastAPI service (`/api`) + served UI | `app/main.py`, `app/service.py` |
| LangGraph (load, advance, calling, detail, faq, decision, review, commit) | `app/graph/` |
| Rules, menus, reply text, slot scheduler | `app/domain/` |
| LangChain model gateway, fake model, prompts, extractor | `app/llm/` |
| FAQ retriever with e5/hash embeddings and cost-refusal guard | `app/rag/` |
| PostgreSQL (truth + checkpointer) and MongoDB (evidence) | `app/db/`, `app/db/sql/` |
| One-page React + Vite dispatcher UI | `web/` |
| Demo day, FAQ, price list, scenario DSL, JSONL samples | `data/` |
| Scenario proof, trace capture, seeder | `scripts/` |
| Flow, integration design, test results, traces | `docs/` |

## Quick start (local demo)

Requires Python 3.11+ (3.12 compatible), Node 20+ for the UI build, and either
Docker or local PostgreSQL + MongoDB.

```powershell
# 1. Databases (or point .env at your own local Postgres/Mongo)
docker compose up -d
docker compose ps        # wait for both to be healthy

# 2. Python environment
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env       # defaults match docker compose

# 3. Build the UI (FastAPI serves web/dist when present)
cd web
npm install --no-audit --no-fund
npm run build
cd ..

# 4. Reset and seed tomorrow's demo day
.\.venv\Scripts\python.exe -m scripts.seed
#    or: python -m scripts.seed --date 2026-12-28

# 5. Start the app (API + built UI)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. For UI development run `npm run dev` inside
`web/` (Vite on port 5173 proxies `/api` to `127.0.0.1:8000`).

No API key is required. With `LLM_BACKEND=auto` and an empty `GEMINI_API_KEY`
the deterministic offline fake model is used; with `EMBEDDING_BACKEND=auto`
the app tries `intfloat/multilingual-e5-small` (`pip install -r
requirements-rag.txt`) and otherwise falls back to the hashed n-gram embedder.

## Using the simulator

The page has a call panel on the left and a workspace on the right (tabs:
**Schedule**, **Needs a human**, **Log**).

1. Pick a visit date and press **Start day run**.
2. Answer the call with keys **1/2/3**, the **Other key** keypad (wrong keys
   are valid input: logged, menu repeated, handoff after three), **No answer**,
   or type speech in the box (500 character cap). Keyboard keys `1`–`3` work
   when focus is not in a text field.
3. Watch the transcript, progress chips and live schedule. Urgent handoffs
   appear first; **Needs a human** shows every open case with a one-line
   reason.
4. At the review pause, choose **Assign & book**, **Keep slot held** or
   **Cancel visit** for each open case and press **Commit day & apply
   schedule**. If a slot was taken meanwhile the API returns `409
   REVIEW_CONFLICT`, the batch is rolled back and the conflicting card is
   highlighted; pick another slot or action and commit again.
5. The final schedule is in the **Schedule** tab; a new date can then be
   started. A committed date cannot be dialled again (`409
   RUN_ALREADY_COMMITTED`); open the committed run from the banner or seed a
   new date.

The last active run id is kept in `localStorage` so a refresh restores the
current prompt or completed day. Error banners always say what happened and
offer a retry or another action.

## Commands

```powershell
# Full test suite (unit + real Postgres/Mongo integration + API)
.\.venv\Scripts\python.exe -m pytest -q --tb=short

# Eight required cases + variants; rewrites docs/test_results.md
.\.venv\Scripts\python.exe -m scripts.run_scenarios

# Successful and injected-timeout traces; rewrites docs/traces.md + JSON
.\.venv\Scripts\python.exe -m scripts.capture_traces

# Seed another demo day
.\.venv\Scripts\python.exe -m scripts.seed --date 2026-12-29
```

Tests use the offline fake model and hash embeddings, so they need no network
or API key. They need real PostgreSQL and MongoDB: set `TEST_POSTGRES_DSN` /
`TEST_MONGO_URI`, or let the fixtures start a private `pgserver` (installed via
`requirements-dev.txt`) and a local `mongod` (`TEST_MONGOD_PATH` or on `PATH`).
They skip only when none is available.

## API contract

All paths are under `/api`; every error uses the shared shape
`{"code": "...", "message": "..."}` with optional `details`.

| Method & path | Purpose |
|---|---|
| `POST /api/runs {visit_date}` | Start a day run → `201` run id + first prompt. `409 ACTIVE_RUN_EXISTS` / `409 RUN_ALREADY_COMMITTED`. |
| `GET /api/runs/{id}` | Run status, current awaited prompt, reply, alerts, handoffs, log, schedule, progress. `404` unknown run. |
| `POST /api/runs/{id}/input {turn_id, type, value}` | Send `dtmf`, `speech` or `no_answer`; returns reply + next prompt. `409 STALE_TURN` for stale/repeated turn id, `422` invalid input. |
| `POST /api/runs/{id}/review {actions:[...]}` | Apply `assign` / `cancel` / `keep_held` in one transaction → updated schedule. `409 REVIEW_CONFLICT` rolls the batch back; review pauses again with a fresh turn id. |
| `GET /api/schedule?date=YYYY-MM-DD` | Rows grouped by technician with slot status. `422` bad date. |
| `GET /api/escalations?date=YYYY-MM-DD` | Human handoff cases with priority, reason code and one-line reason. `422` bad date. |
| `GET /api/health` | Postgres/Mongo status and active model/embedder backends. |

## Configuration

See `.env.example` for all values. The main knobs:

- `POSTGRES_DSN`, `MONGO_URI`, `MONGO_DB` — databases. PostgreSQL holds visits,
  slots, `call_responses`, `schedule`, the `runs` registry and the LangGraph
  checkpointer; MongoDB holds `call_transcripts`, `extractions`,
  `decision_logs`.
- `LLM_BACKEND` (`auto|gemini|fake`), `GEMINI_API_KEY`, `GEMINI_MODEL`
  (default `gemini-3.5-flash-lite`), `LLM_TIMEOUT_SECONDS`, `LLM_FAULT`
  (`none|timeout|bad_output|first_timeout`).
- `EMBEDDING_BACKEND` (`auto|e5|hash`), `EMBEDDING_MODEL`,
  `RAG_MIN_SCORE_HASH`, `RAG_MIN_SCORE_E5`.
- `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`,
  `LANGSMITH_ENDPOINT`.
- `CORS_ORIGINS`, `MAX_SPEECH_CHARS` (500), `CALLING_HOUR_START` /
  `CALLING_HOUR_END` (9–20).

## Reliability guarantees

- **Urgency and opt-out first:** every customer utterance at every step is
  checked by keyword rules; a model-reported flag also escalates. A burning
  smell plays the safety script and raises an urgent handoff immediately at the
  top of the queue. "Do not call me again" apologises, sets
  `customers.do_not_call` at once, ends the call, is checked before every later
  call and offer, and never auto-cancels the visit.
- **Wrong keys and no answer:** wrong key 7 three times → repeated menu, then
  handoff with the slot kept held. No answer → logged, one retry, then handoff;
  never auto-cancelled.
- **No double booking:** `uq_schedule_active_slot` and `uq_schedule_active_visit`
  are PostgreSQL partial unique indexes; review and reschedule batches are
  transactions that roll back as a whole on conflict.
- **Model failure:** keypad flow works with the model down; a speech detail
  gets one model retry, then a human handoff. No invented bookings or prices.
- **Cost questions:** never estimated; polite refusal + handoff, call resumes,
  schedule unchanged.
- **FAQ answers:** retrieved only from grounded entries; below threshold →
  refusal + handoff.
- **Pause/resume safety:** one `interrupt()` per interactive node, repeat-safe
  writes, `turn_id` stops double clicks.

## Deliverables and docs

- [docs/flow.md](docs/flow.md) — graph, state, call walk-through, limits, data
  split and model/retrieval boundaries.
- [docs/integration.md](docs/integration.md) — one-page production integration
  design (platform/telephony interfaces, new tables, failure handling,
  observability).
- [docs/test_results.md](docs/test_results.md) — scenario proof for the eight
  required cases plus variants, generated from `data/scenarios.yaml`.
- [docs/traces.md](docs/traces.md) and `docs/traces/` — successful trace and
  injected-timeout trace (labelled `injected-failure`; local structured trace
  fallback when LangSmith is not configured).
- [data/finetune.jsonl](data/finetune.jsonl) — 10 validated JSONL samples.
- [DEVELOPMENT_PROGRESS.md](DEVELOPMENT_PROGRESS.md) — phase-by-phase build log
  and verification evidence.

## Honest limitations

- **Live Gemini verified on a sample, not the full automated suite:** every
  automated test and scenario in `docs/test_results.md` runs on the
  deterministic fake model (`LLM_BACKEND=fake`) so it stays reproducible and
  offline. A manual live HTTP probe against `gemini-3.5-flash-lite` with prompt
  v2 verified the charge FAQ answer plus problem and landmark extraction for
  visits 1-2; the live path is configurable via `LLM_BACKEND` /
  `GEMINI_API_KEY`, but a full live 10-visit day is not part of the committed
  evidence.
- **Live LangSmith unavailable:** a local key is configured, but the LangSmith
  ingest endpoint returns `403 Forbidden` for this workspace/key, so the
  committed traces are the local structured fallback emitted by the same
  instrumentation code. Automated tests and scenario runs force LangSmith off
  (`LANGSMITH_TRACING=false`) and stay offline; live trace upload remains
  unverified.
- **E5 embeddings not downloaded:** `sentence-transformers` is not installed in
  this environment, so `EMBEDDING_BACKEND=auto` used the hashed n-gram fallback
  (`hash-ngram-v1`, dim 512). Install `requirements-rag.txt` to use
  `intfloat/multilingual-e5-small`; the E5 threshold is configurable and was
  not calibrated against live scores here.
- **Docker not used locally:** no Docker daemon was available, so verification
  ran against a real local PostgreSQL and MongoDB (`pgserver` / local `mongod`)
  rather than the `docker-compose.yml` services. The compose file is provided
  but was not started during verification.
- **Video not recorded:** the 3-minute demo video was not produced because this
  environment cannot record screen/audio. The scenario runner and traces are
  the reproducible walkthrough instead.
- **No git remote:** everything is committed locally on `main`; pushing
  requires adding a remote (see below).
- **Pre-existing lint:** `ruff check .` reports 19 line-length (`E501`) notices
  in long Hindi message strings, prompt text and two DB test lines from earlier
  phases; all Phase 6 files pass `ruff check`.
- **One sequential run per date:** the simulator runs calls one at a time in
  one graph run (fine for ten visits); production parallelism would give each
  call its own thread/queue, as described in `docs/integration.md`.

## Connecting a Git remote

```powershell
git remote add origin <your-repo-url>
git push -u origin main
```
