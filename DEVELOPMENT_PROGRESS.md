# Shramii Voice AI Agent — development progress

This log records each phase, what was built, how it was verified and what
remains limited. Branches were merged into `main` with `--no-ff` merges after
their checks passed.

## Phase status

| Phase | Branch | Status | Summary |
|---|---|---|---|
| 0. Scaffold & config | `main` (`76dc4b4`) | Done | Python project config, `.env.example`, `docker-compose.yml`, `.gitignore`, settings loader. |
| 1. Database layer | `feat/database` (`1c4d0f7`) | Done | PostgreSQL schema/migrations, partial unique indexes blocking double booking, seed data, MongoDB evidence layer, tests. |
| 2. Rules, messages, scheduler | `feat/rules` (`0b227ae`) | Done | Safety and opt-out guards, menu rules, Hindi/English/Hinglish message catalogue, slot scheduler. |
| 3. LLM gateway | `feat/llm` (`94faa98`) | Done | LangChain model gateway (Gemini + deterministic fake), fault switch, versioned prompts, structured extractor with one retry. |
| 4. RAG FAQ | `feat/rag` (`072acec`) | Done | FAQ/price retriever, E5-to-hash embedder fallback, similarity thresholds, refusal + handoff for cost questions. |
| 5. LangGraph & proof assets | `feat/graph` (`62d1d87`), `feat/proof` (`796c5fd`) | Done | Three-agent day graph with `interrupt()`, Postgres checkpointer, review/commit, 9 scenarios passing, JSONL samples, trace capture. |
| 6. API & simulator | `feat/api` (`be30b27`) | Done | FastAPI `/api` contract, `RunService`, active-run and stale-turn guards, React/Vite one-page UI served by FastAPI. |
| 7. Docs & submission | `docs/submit` (this commit) | Done | README, flow and integration docs, refreshed scenario/trace evidence, progress log, final checks. |

## Phase 0–5 highlights

- **Schema and constraints:** `customers`, `technicians`, `technician_slots`,
  `visits`, `waiting_list`, `call_responses`, `schedule`, `runs`. Double
  booking is prevented by PostgreSQL itself through
  `uq_schedule_active_slot` and `uq_schedule_active_visit` (`WHERE status <>
  'released'`), with `held` also reserving a slot.
- **Graph:** `load_day → advance → calling/detail/faq/decision → review →
  commit`. Each interactive node has exactly one `interrupt()`; database writes
  happen after resume and are repeat-safe. `should_review` enters review only
  when open handoffs exist, so a day with no handoffs commits directly.
- **Eight required cases** plus `case_4_unclear_reply` are encoded in
  `data/scenarios.yaml` and verified by `scripts/run_scenarios.py`; results are
  in `docs/test_results.md` (9/9 PASS at the last run) with 10 samples in
  `data/finetune.jsonl`.
- **Traces:** `scripts/capture_traces.py` records one successful call and one
  call with an injected model timeout labelled `injected-failure`
  (`docs/traces.md`, `docs/traces/*.json`). LangSmith tracing is enabled when
  `LANGSMITH_API_KEY` and `LANGSMITH_TRACING=true`; otherwise the local
  structured fallback is used.

## Phase 6: API and one-page simulator

### Backend

- `app/service.py` — `RunService`: process lock plus the PostgreSQL partial
  unique active-run index; auto-seeds an empty date from `data/seed.yaml`;
  validates `turn_id` (stale/repeated → `409 STALE_TURN`); caps speech at 500
  characters (`422`); maps the graph snapshot and interrupt payload to
  `RunView`; applies review batches and maps `ReviewConflictError` to `409
  REVIEW_CONFLICT` with per-case details and a fresh review prompt; serves
  schedule and escalation queries.
- `app/main.py` — `create_app(settings)` with lifespan wiring
  `PostgresStore` (migrate), `PostgresSaver` checkpointer (`setup()`),
  `MongoStore.ensure_indexes()`, `ModelGateway`, `FaqService` and the compiled
  graph; CORS from `CORS_ORIGINS`; shared error body `{code, message}` for
  service, validation, HTTP and unexpected errors; `/api/health`; and static
  serving of the built `web/dist` UI (SPA fallback, `/api/*` never captured).
- `app/db/sql/003_runs.sql` — `runs` registry with partial unique index
  `uq_runs_single_active`. A committed visit date cannot be re-run
  (`409 RUN_ALREADY_COMMITTED`).
- `tests/test_api.py` — 10 API tests against real PostgreSQL and MongoDB via
  `TestClient` (full day, active-run conflict, stale turn, invalid input,
  speech cap, review conflict then commit, schedule/escalations, auto-seed,
  zero-handoff direct commit, committed-date guard).

### Frontend (`web/`)

- React 19 + Vite 8 single page with two panels (stacks on narrow screens).
- Left call panel: transcript with `aria-live`, keypad 1/2/3 + Other keys,
  **No answer**, speech box with 500-char counter, loading "agent replying"
  state, review/commit card. Keys `1`–`3` work from the keyboard when focus is
  not in an input and no modifier is held.
- Right workspace: **Schedule** (rows grouped by technician, textual
  Booked/Held/Open labels and a summary), **Needs a human** (urgent first,
  one-line reasons, review controls `assign`/`cancel`/`keep_held`, per-card
  conflict display) and **Log** (newest first).
- Error banners use the shared API error shape, explain what happened and
  offer a retry or direct action (open active run, open committed run). Empty
  states invite starting a run. Active run id persists in `localStorage`.

### Verification performed

- `npm install` and `npm run build` succeeded (25 modules; `dist/index.html`,
  CSS ~26 kB, JS ~259 kB).
- `pytest -q --tb=short`: **239 passed** in 42.14s (full suite, offline fake
  model + hash embeddings, real PostgreSQL and MongoDB).
- `pytest tests/test_api.py`: 10 passed.
- `ruff check` on all Phase 6 files: passed.
- `scripts.run_scenarios`: **9/9 PASS**, `docs/test_results.md` refreshed.
- `scripts.capture_traces`: wrote `docs/traces.md` and both trace JSON files.
- Browser verification of the served UI (`http://127.0.0.1:8000`): first-run
  empty state, schedule grid, start run, keypad and keyboard shortcuts, speech
  answers, progress chips, tab counts, full day journey through waiting-list
  offers to review; `Needs a human` cards; conflict review with technician 2 /
  slot `12-14` returned `409 REVIEW_CONFLICT` with the banner and highlighted
  card; switching to `Keep slot held` committed successfully (`Day committed:
  2 booked, 1 held, 7 open of 10 slots`); Log showed 43 entries including the
  rolled-back conflict not applied; reload restored the committed run;
  starting the same committed date showed the `RUN_ALREADY_COMMITTED` banner
  with "Open committed run".
- Note on local environment: no Docker daemon was available, so real local
  PostgreSQL (`pgserver`, `.pgdata`) and MongoDB 8.0.4 (`.mongodata`) were
  used with the app `.env`. Tests start their own private instances because
  `TEST_POSTGRES_DSN` is unset.

### Known limitations at end of Phase 6

- Live Gemini calls, live LangSmith traces and the E5 embedding model were not
  exercisable in this environment (no keys, `sentence-transformers` not
  installed); documented in the README. The fake model, hash embedder,
  fault-injection switch and local trace fallback cover the logic paths.
- The `Keypad` click flow was re-exercised via keyboard shortcuts and speech
  input; one earlier combined snapshot/click sequence produced an extra key
  event, treated as a stale element-ref artifact rather than a repeated
  trigger, because repeated clean runs applied one input per click/keypress.
- The 3-minute demo video was not recorded (no screen recorder here).

## Phase 7: docs and submission

- Added `README.md` (quick start, UI usage, commands, API table, config,
  reliability guarantees, honest limitations, remote instructions).
- Added `docs/flow.md` (graph, state, call steps, guard limits, Postgres vs
  MongoDB, model/RAG boundaries, API/UI loop).
- Added `docs/integration.md` (production integration design: interfaces,
  `webhook_events`/`outbox`/external ids, sequence, failure handling,
  observability/deployment).
- Refreshed `docs/test_results.md`, `docs/traces.md` and `docs/traces/*.json`.
- Final verification on this branch: full pytest suite, ruff on changed Python
  files, scenario runner and trace capture all re-run before merge.
- No remote is configured; all commits are local on `main` pending a remote
  URL from the user.
