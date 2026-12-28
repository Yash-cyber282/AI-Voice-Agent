# Shramii Voice AI Agent — flow

This page explains how one evening-before run moves through the graph, the
databases and the browser simulator. The companion pages are
[integration.md](integration.md) (how this fits a real platform),
[test_results.md](test_results.md) (the eight required cases and variants) and
[traces.md](traces.md) (two recorded traces, one with an injected timeout).

## 1. Core principle

**The model reads language; plain Python makes every decision.**

| Layer | Owns | Never does |
|---|---|---|
| `app/domain/` | Rules, guard phrases, menus, slot logic, reply text, API shapes | Touches a database or a model |
| `app/llm/` | LangChain structured output: utterance extraction and FAQ answer wording | Decides bookings, routes or handoffs |
| `app/rag/` | FAQ loading, embedding retrieval, similarity threshold, refusal | Promises a price or invents an answer |
| `app/graph/` | LangGraph state, conditional routing, `interrupt()` pauses, handoffs | Calls a model for keypad input |
| `app/db/` | PostgreSQL (source of truth) and MongoDB (evidence) | Lets app checks replace database constraints |
| `app/main.py` + `app/service.py` | HTTP validation, one-active-run rule, review mapping, static UI | Contains business rules |
| `web/` | Thin React simulator that only calls `/api` | Talks to a model or database directly |

## 2. Graph at a glance

One graph run covers one visit date. Calls are handled one at a time. Each
customer prompt is a LangGraph `interrupt()`; the API resumes the graph with one
input (`dtmf`, `speech` or `no_answer`).

```mermaid
flowchart TD
    START([START]) --> LOAD["1. load_day<br/>Load tomorrow's pending visits & queue"]
    LOAD --> ADV["2. advance<br/>Pop next visit, check Do-Not-Call"]

    ADV -->|"Active visit"| CALL["3. calling (interrupt)<br/>1 Confirm / 2 Cancel / 3 Reschedule / Wrong Key / No Answer"]
    CALL -->|"1 Confirm or 3 Reschedule"| DET["4. detail (interrupt)<br/>Problem, landmark, time slot, safety & contradiction"]
    CALL -->|"2 Cancel / No Answer / Opt-Out / 3x Wrong Key"| ADV
    DET -->|"Question?"| FAQ["5. faq (RAG)<br/>Answer from FAQ or escalate"]
    FAQ -->|"Resume"| DET
    DET -->|"Call finished"| ADV

    ADV -->|"Queue empty"| DEC["6. decision<br/>Place firm reschedules & offer freed slots to waiting list"]
    DEC -->|"Waiting-list offer"| ADV
    DEC -->|"Open handoffs > 0"| REV["7. review (interrupt)<br/>Dispatcher resolves handoffs atomically"]
    REV -->|"Conflict"| REV
    REV -->|"Accepted"| COM["8. commit<br/>Save final schedule, log & reply"]
    DEC -->|"No open handoffs"| COM
    COM --> END([END])
```

```text
START
  |
load_day            load tomorrow's visits, build the pending call queue
  |
advance             pop next visit, re-check do-not-call, create call context;
  |                 after calls: place reschedules / queue waiting-list offers
  |
  +--> calling      greets, menu 1 confirm / 2 cancel / 3 reschedule          --+
  +--> detail       problem, landmark, preferred time, confirm slot,           |
  |                 slot offer, contradiction check                            |
  +--> faq          grounded FAQ answer, then resumes the pending question     |
  +--> decision     waiting-list offers, reschedules, completion flag          |
  +--> review       end-of-day pause for open handoffs (interrupt)             |
  +--> commit       commits the board summary, log and reply, then END         |
                                                                                |
calling / detail / faq / decision --> next interactive node / advance / review / commit
review --accepted--> commit        review --conflict--> review (same pause, new turn id)
commit --> END
```

Node implementations:

| Node | File | Responsibility |
|---|---|---|
| `load_day` | `app/graph/calling.py` | Read the day's visits; queue `pending` visits only. Read-only. |
| `advance` | `app/graph/calling.py` | Pop the queue, check do-not-call before dialling (skips with a handoff), create the call context; after calls, hand over to Decision. |
| `calling` | `app/graph/calling.py` | Level-1 menu for visits (`1/2/3`) and waiting-list offers (`1/2/3`), wrong-key counting, confirm/cancel/reschedule transitions, speech guard and model fallback. |
| `detail` | `app/graph/detail.py` | Problem, landmark and time-slot questions; slot offers; contradiction handling; FAQ hand-off and resume. |
| `faq` | `app/graph/faq_node.py` | One FAQ lookup and answer; returns to the question the customer was answering. |
| `decision` | `app/graph/decision.py` | Close DNC waiting entries, place firm reschedules atomically, hand off tentative/full/unclear preferences, offer freed slots to waiting-list customers. |
| `review` | `app/graph/review.py` | Pause with all handoffs; apply the dispatcher batch atomically in PostgreSQL; pause again with conflicts or finish. |
| `commit` | `app/graph/review.py` | Build the final grouped board, log `commit_schedule`, return the committed reply. |

Conditional edges live in `app/graph/build.py`. `review` is entered only when
at least one handoff is `open`; a day with an empty human queue commits
directly from Decision.

### Graph state (`AgentState`, `app/graph/state.py`)

`run_id`, `visit_date`, `day_visits`, `queue`, `queue_total`, `call`,
`pending_offer`, `results`, `offer_results`, `handoffs`, `log`, `alerts`,
`reply`, `decision_complete`, `review_done`, `review_actions`,
`review_conflict`, `review_attempt`, `schedule`, `phase`.

The LangGraph checkpointer stores this state in PostgreSQL after every step.
The API adds `runs` (`app/db/sql/003_runs.sql`) to track status and enforce at
most one active run with a partial unique index.

## 3. One call, step by step

1. **Start.** `POST /api/runs {visit_date}` inserts a run row, seeds the mock
   day when the date has no visits, and invokes the graph. `load_day` queues
   pending visits; `advance` checks do-not-call and creates the call context.
2. **Menu.** `calling` shows a greeting and an `interrupt()` payload with
   `turn_id`, options and text. Keys `1`, `2` and `3` are handled in plain
   Python; no model call is made. A wrong key (for example `7`) is a **valid
   input**: it is saved in `call_responses` as `invalid_key`, the agent repeats
   the menu, and after three invalid keys the visit is handed to a human with
   the slot left `held`.
3. **Confirm path.** Key `1` books the slot if it is still free
   (`schedule.status = 'booked'`), then `detail` asks for the problem and
   landmark by speech, then confirms the slot. Each open question retries
   once (`MAX_DETAIL_TRIES`) before handing off; a confirmed visit always keeps
   its booking while the human checks the missing detail.
4. **Cancel path.** Key `2` releases the slot (`released`) and marks the visit
   `cancelled`. Released slots become candidates for waiting-list offers in
   Decision.
5. **Reschedule path.** Key `3` leads to a preferred-time question. A firm
   preference is saved for Decision; a tentative preference ("after lunch,
   maybe") gets one open slot offered and is booked only on a clear yes,
   otherwise handed off; a request for a full slot gets the full message and
   open alternatives (or another date), never a double booking.
6. **No answer.** `no_answer` is logged (`call_responses`), retried once as
   attempt 2, then handed off ten seconds later with the slot still `held`; the
   visit is never auto-cancelled.
7. **Contradiction.** If a customer confirms with `1` and later says they will
   not be home, `detail` asks whether to cancel or reschedule. A clear choice
   is applied; an unclear one goes to a human without silently releasing the
   slot.
8. **Urgency and opt-out first.** Every customer utterance at every step is
   checked by `check_guards()` **before** routing or any model call. A keyword
   rule or a model-reported flag escalates: a burning smell plays the safety
   script and ends the call at once with an `urgent` handoff at the top of the
   queue; "do not call me again" apologises, sets `customers.do_not_call` and
   ends the call immediately. Later calls and offers re-check the flag before
   dialling; DNC visits stay held for a human, never auto-cancelled.
9. **FAQ detour.** A question during any step goes to `faq`, which retrieves
   from the 21 grounded entries (`data/faq.md`, `data/price_list.md`). An
   answer above the similarity threshold is returned and the previous question
   is shown again. Below the threshold—and for **any repair-cost estimate**—
   the agent refuses politely, opens a handoff, and the call resumes; the
   schedule is unchanged.
10. **Human handoffs never stop the day.** Each handoff has priority, reason
    code, one-line reason, agent, visit and timestamp, and is saved in state
    and MongoDB. Urgent alerts are returned in `alerts` immediately; the call
    then moves to the next visit.
11. **After all calls, Decision** places firm reschedules atomically, hands off
    tentative/unclear/full ones with a one-line reason, and offers open slots to
    waiting-list entries ranked by priority, slot fit and time added. An offer
    call is queued and the offered slot is held until accept/decline.
12. **End of day.** Open handoffs trigger the `review` pause; otherwise Decision
    commits directly. The dispatcher submits `assign`, `cancel` or `keep_held`
    for cases in one batch. PostgreSQL applies all actions in one transaction:
    if any slot is taken, the whole batch rolls back and the API returns `409
    REVIEW_CONFLICT` with per-case details; the UI highlights the case and the
    review pauses again with a fresh `turn_id`. On success the queue is cleared
    and `commit` records the final schedule summary.

### Pause / resume safety

- Every interactive node has exactly **one** `interrupt()` and computes its
  prompt before pausing.
- Side effects (database writes, Mongo evidence, log entries) happen **after**
  resume and are repeat-safe: `call_responses` and `schedule` use natural keys
  and upserts; Mongo writes use deterministic `_id` values.
- `turn_id` is generated from run, visit, attempt and turn (for example
  `run-20261228-abc12345:call:1:a1:t1`, or `run-...:review:1`). The API rejects
  a stale or repeated `turn_id` with `409 STALE_TURN`, so a double click cannot
  apply an answer twice.
- The keypad menu and all rule decisions work with the model unavailable. If a
  speech detail needs the model and the model fails after one retry, the case
  goes to a human; the call does not produce a made-up answer.

## 4. Guard rails and exact limits

| Rule | Value | Where |
|---|---|---|
| Invalid menu keys before handoff | 3 | `MAX_MENU_KEYS`, `calling.py` |
| No-answer attempts | 2 (one retry) | `MAX_CALL_ATTEMPTS`, `calling.py` / `detail.py` |
| Open detail question tries | 2 | `MAX_DETAIL_TRIES`, `detail.py` |
| Speech length cap | 500 characters | API setting `MAX_SPEECH_CHARS`, `service.py` |
| Model retry on timeout / bad structured output | once, then handoff | `app/llm/model.py` |
| Urgency check | keyword rule OR model flag, every utterance | `app/domain/rules.py` |
| Opt-out check | keyword rule OR model flag, every utterance and before every call | `app/domain/rules.py`, `advance` |
| Cost estimate | always refuse and open a handoff | `is_cost_estimate_question`, `faq.py` |
| Calling window | configurable 09:00–20:00; unresolved by 20:00 cut-off is queued for a human | `rules.py` plus the integration design |
| One active run | API lock + partial unique index, plus one committed run per visit date | `app/service.py`, `003_runs.sql` |

## 5. PostgreSQL vs MongoDB

**PostgreSQL is the source of truth** (`app/db/sql/`, `app/db/postgres.py`):
`customers`, `technicians`, `technician_slots`, `visits`, `waiting_list`,
`call_responses`, `schedule`, plus `runs` and the LangGraph checkpointer tables.
No double booking is enforced by the database itself:

- `uq_schedule_active_slot (technician_id, visit_date, slot_code) WHERE status <> 'released'`
- `uq_schedule_active_visit (visit_id) WHERE status <> 'released'`

Two concurrent bookings for the same slot race on the same unique index and
exactly one commits. `held` also reserves its slot. Review actions and
reschedules run inside transactions so a conflict rolls the whole batch back.

**MongoDB is the evidence store** (`app/db/mongo.py`): `call_transcripts`
(one document per call), `extractions` (each model reading and flags) and
`decision_logs` (one entry per decision with `sent_to_human`, reason code,
reason text and trace id). Writes are idempotent upserts with retries; if
MongoDB is temporarily down the booking has already committed in PostgreSQL and
the failure is logged, never reversed.

## 6. Model and retrieval boundaries

- `ModelGateway` (`app/llm/model.py`) wraps Gemini (`langchain-google-genai`,
  configurable with `GEMINI_MODEL`, default `gemini-3.5-flash-lite`) or the
  deterministic offline `FakeChatModel` (`LLM_BACKEND=fake`, used by tests).
  Structured output is Pydantic-validated; timeout or bad output is retried
  once, then routed to a human.
- `LLM_FAULT` (`none`, `timeout`, `bad_output`, `first_timeout`) injects the
  failure shown in the second trace without changing code.
- Speech is sanitised before prompting; spoken instructions can change extracted
  fields but never booking rules, keys or routing.
- `FaqService` (`app/rag/faq.py`) embeds FAQ entries with
  `intfloat/multilingual-e5-small` when `sentence-transformers` is installed,
  otherwise falls back to a deterministic hashed n-gram embedder (`EMBEDDING_BACKEND=auto`).
  Retrieval returns top-3 with cosine scores; below the calibrated threshold the
  answer is a refusal plus handoff. The answer wording is passed through a
  structured `FaqAnswer` call, with a grounded fallback if the model fails.

## 7. API and UI loop

Implemented in `app/main.py`, `app/service.py` and `web/src/App.jsx`:

1. `POST /api/runs` → run id and first prompt (`409` if a run is active or the
   date is already committed).
2. Left panel shows the transcript and controls: keys `1/2/3` (also keyboard
   `1/2/3`), **Other key**, **No answer**, and a speech text box capped at 500
   characters. `POST /api/runs/{id}/input` sends `{turn_id, type, value}`.
3. The right panel has **Schedule** (rows grouped by technician, textual
   Booked/Held/Open labels), **Needs a human** (urgent first, one-line reasons,
   review controls and commit) and **Log** (newest first).
4. On review, choosing **Assign & book**, **Keep slot held** or **Cancel visit**
   for each open case and pressing commit calls `POST /api/runs/{id}/review`.
   A `409` conflict shows the rejected slot on the card and in an error banner;
   the schedule is untouched.
5. After commit the run status becomes `completed` and the final schedule is
   shown from `GET /api/schedule?date=`. `GET /api/escalations?date=` returns
   the run's handoffs with reasons.

Errors always use the shared body `{"code": ..., "message": ...}` (with
optional `details`), and the browser keeps the last active run id in
`localStorage` so a refresh restores the current prompt or completed schedule.
