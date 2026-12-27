# Shramii Voice AI Agent — integration design

This is the one-page integration design (F13). The repository runs the full
evening-before flow behind its own `/api` and a browser simulator; the adapters
below describe how the same graph plugs into a real repair-service platform and
telephony provider in production. Nothing in this page calls an external
system today.

## 1. Boundary and principle

- **PostgreSQL** remains the source of truth for visits, slots and bookings;
  **MongoDB** remains evidence (transcripts, extractions, decision logs).
- **LangGraph** owns one run per visit date and pauses at `interrupt()` for
  every customer input and for the dispatcher review.
- **Rules stay in Python**: the model reads speech, never books, cancels or
  changes a do-not-call flag.
- **Idempotency everywhere**: every external call and webhook carries its own
  event/call id, and every internal write is repeat-safe after a graph resume.

## 2. Interfaces

| Interface | Direction | Purpose | Map to this repo |
|---|---|---|---|
| Platform webhooks `visit.created`, `visit.updated`, `visit.cancelled` | Platform → Shramii | Keep visits current | Verify signature, store in `webhook_events`, upsert `visits` + `customers` + `technician_slots`; a cancellation releases `schedule` rows before the next run. |
| Platform `GET /visits` and technician availability | Shramii → Platform | Nightly reconciliation | Replace or back `scripts/seed.py`; compare by `external_id` and `external_version`, seed a new visit date, close stale visits. |
| Platform `PATCH /visits/{id}` and `POST /handoffs` | Shramii → Platform | Return outcomes and human cases | After review/commit (or as each call ends), send schedule status, problem, landmark and handoff summaries through the outbox. Mirrors `POST /api/runs/{id}/review` results and `GET /api/escalations?date=`. |
| Telephony place-call API; input and status webhooks | Shramii ↔ Telephony | Run calls | For each prompt, place or continue a call using the customer's phone and language. DTMF/speech/no-answer webhooks map 1:1 to `POST /api/runs/{id}/input {turn_id, type, value}`. |
| Dispatcher UI | Browser → Shramii | Operate the day | Existing React page calls `/api/runs`, `/api/runs/{id}/input`, `/api/runs/{id}/review`, `/api/schedule`, `/api/escalations`. |

**Telephony input mapping:** keypad result → `type: "dtmf"`; ASR transcript →
`type: "speech"` (cap 500 characters); unanswered/busy/voicemail → `type:
"no_answer"`. A timeout, hangup or unclear ASR is treated like a failed model
turn: retry once when safe, then a human handoff; never auto-cancel.

**Outbound call mapping:** `turn_id` is sent with the call context so a late or
duplicate telephony webhook is rejected with `409 STALE_TURN` instead of being
applied twice. Urgency and opt-out are re-checked on every webhook before any
routing, and do-not-call plus the permitted calling window (configured
`CALLING_HOUR_START`–`CALLING_HOUR_END`, default 09:00–20:00) are checked
before any call is placed, including waiting-list offers.

## 3. Data additions for production

| Addition | Purpose |
|---|---|
| `webhook_events (event_id PK, source, received_at, payload_hash, processed_at)` | Deduplicate retried webhooks; process each event id once. |
| `outbox (id, aggregate_type, aggregate_id, event_type, payload, attempt, next_attempt_at, delivered_at, last_error)` | Reliable delivery to the platform when it is down; rows are written in the same PostgreSQL transaction as the visit/schedule change. |
| `visits.external_id`, `visits.external_version`, `customers.external_id` | Match platform records and compare versions before writing; unique indexes on external ids. |
| `handoffs.external_id` and delivery state | Track the platform ticket created by `POST /handoffs` so retries do not open duplicates. |
| Call job queue keyed by `run_id`, `call_id`, `turn_id` | Run calls in parallel in production (this demo uses one sequential graph run, which is enough for 10 visits). |

Existing scheduling constraints (`uq_schedule_active_slot` and
`uq_schedule_active_visit`, both `WHERE status <> 'released'`) stay in place as
the final guard against double booking from any adapter.

## 4. End-to-end sequence

1. **Nightly sync** pulls tomorrow's visits, customers, DNC flags and
   technician slots; reconciliation writes one consistent day and seeds any new
   rows. Empty dates in the demo are auto-seeded from `data/seed.yaml`.
2. **Evening run** starts (`POST /api/runs` or scheduler). The graph calls each
   visit once; telephony webhooks (or the simulator) resume it one input at a
   time. Every result goes to PostgreSQL; evidence goes to MongoDB.
3. **During calls**, urgent safety flags alert immediately (`alerts` / urgent
   handoffs first, then platform `POST /handoffs` with priority `urgent`);
   opt-outs set PostgreSQL `do_not_call` immediately and are checked before
   every later call and waiting-list offer.
4. **After calls**, Decision places firm reschedules and waiting-list offers
   through the same atomic booking path.
5. **Dispatcher review** clears open human cases with `assign`, `cancel` or
   `keep_held`; the whole batch commits or rolls back in one PostgreSQL
   transaction. A rejected slot returns `409 REVIEW_CONFLICT`; nothing in that
   submission is applied.
6. **Commit** writes an outbox event for each changed visit and handoff.
   Delivery workers call `PATCH /visits/{id}` and `POST /handoffs` with
   exponential backoff until the platform acknowledges them.

## 5. Failure handling

| Failure | Handling |
|---|---|
| Duplicate or out-of-order webhook | Deduplicate by `event_id` in `webhook_events`; compare `external_version` before writing; stale events are recorded and ignored. |
| Platform unavailable | Outbox retries with growing delays; after the retry budget expires, raise an alert to the dispatcher and keep the local committed schedule as truth. |
| Call or telephony fails | One retry (same as `no_answer` attempt 2), then add the visit to the manual call list as a human handoff; slot stays `held`, never auto-cancelled. |
| Model unavailable, timeout or bad output | Keypad menu keeps working; a speech detail gets one model retry, then the case goes to a human with the one-line reason. No invented booking change. |
| Visit changes during a call | Check `external_version` / visit row before writing; on mismatch stop the write, hand off to a human, and keep the slot as it was. |
| Unresolved at 20:00 cut-off | Open handoffs and unreachable visits go to the manual call list; the dispatcher still sees them at the top of the queue. |
| Do-not-call or outside calling hours | Checked before every dial and offer; DNC visits and offers are skipped and handed to a human, never dialled and never auto-cancelled. |
| Duplicate resume / double click | `turn_id` check returns `409 STALE_TURN`; database writes use natural keys and idempotent upserts. |

## 6. Security, observability and deployment

- **Secrets and auth:** `GEMINI_API_KEY`, `LANGSMITH_API_KEY` and database
  credentials come only from the environment (`.env` is gitignored;
  `.env.example` has placeholders). Production adds platform API keys, HMAC
  signature checks on every webhook, and least-privilege database roles.
- **Prompt safety:** speech is capped at 500 characters and sanitised before
  prompting; spoken instructions are treated as untrusted data and cannot
  change rules, keys, DNC or pricing. Cost questions always refuse and open a
  handoff.
- **Tracing and logs:** every graph node, model call and FAQ lookup is a
  LangChain/LangGraph runnable tagged with `run_id`, `call_id` (where present),
  prompt version and operation. `docs/traces.md` shows a successful trace and
  a trace with an injected timeout labelled `injected-failure`. Production
  ships structured logs tagged with run/call ids and an error tracker.
- **Operations:** alert on unresolved urgent cases, back up PostgreSQL with
  point-in-time recovery, monitor outbox age and model latency, and size the
  call-worker queue for peak evening volume.
- **Demo deployment:** `docker compose up -d` for PostgreSQL and MongoDB, app
  and built UI served locally from FastAPI (`uvicorn app.main:app`), or Vite
  dev server proxying `/api`. Production would add CI checks on push, a real
  telephony adapter and a call-worker queue; the graph and `/api` contract stay
  the same.
