# Shramii Voice AI Agent — LangSmith traces (successful + injected failure)

Captured by `python -m scripts.capture_traces` on 2026-12-28 08:09 UTC for visit date `2026-12-29`.

| Trace | Kind | Run name | LangSmith URL | Model |
|---|---|---|---|---|
| success | `success` | `shramii-success-visit-charge-faq` | [https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-a40e-76a2-82b3-9d3e72b34b1e?poll=true](https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-a40e-76a2-82b3-9d3e72b34b1e?poll=true) | `fake-deterministic` |
| injected_failure | `injected_failure` | `shramii-injected-timeout-failure` | [https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-b67c-7661-a730-02ae1a0cfbfc?poll=true](https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-b67c-7661-a730-02ae1a0cfbfc?poll=true) | `fake-deterministic` |

## How to capture the live LangSmith traces

The graph nodes, model calls and FAQ lookups are wrapped with LangChain runnables and every run carries `run_name`, tags and metadata (including the prompt version). To record the live LangSmith traces:

1. Set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY=...` and optionally `LANGSMITH_PROJECT` in `.env` (see `.env.example`).
2. Run `python -m scripts.capture_traces`. The script attaches a `LangChainTracer` to each graph run and writes the root LangSmith URL into this page and into both JSON trace files.
3. Open the two URLs in LangSmith. The failure trace is labelled `injected-failure` / `llm-timeout` and its metadata has `injected_fault: timeout`.

**Limitation:** no `LANGSMITH_API_KEY` was configured while building this repository, so live LangSmith upload and the two URLs were not verified here. The structured traces below are the local fallback captured from the same code path (real LangGraph routing, real model gateway, real PostgreSQL and MongoDB). Live Gemini calls are also unverified for the same reason: the offline deterministic fake model was used.

## Trace 1 — success: keypad confirm, grounded FAQ answer, details, confirmed slot

Successful call: keypad confirm, grounded FAQ answer, details saved, slot confirmed.

| Field | Value |
|---|---|
| Kind | `success` |
| Run name | `shramii-success-visit-charge-faq` |
| Run ID | `trace-success` |
| Injected fault | `none` |
| Model | `fake-deterministic` (backend `fake`) · prompt `v2` |
| Embeddings | `hash` · `hash-ngram-v1` · 21 FAQ entries |
| LangSmith URL | [https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-a40e-76a2-82b3-9d3e72b34b1e?poll=true](https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-a40e-76a2-82b3-9d3e72b34b1e?poll=true) |
| LangSmith status | LangSmith tracing enabled; run URL captured from the root run. |
| Local JSON backup | `docs/traces/success_trace.json` |

### Graph steps, model calls and decisions

#### Step 1 — _(start run)_

- **Graph nodes:** `load_day` → `advance`
- **Agent reply:** —
- **Next prompt:** `menu · visit 1`
- **Model calls:** none
- **Decision:** `calling` / `start_call` / `START_CALL` — Calling Asha Verma about tomorrow's washing machine visit (10 am to 12 pm); do-not-call checked

#### Step 2 — key `1`

- **Graph nodes:** `calling`
- **Agent reply:** Thank you, your visit for tomorrow, 10 am to 12 pm, is confirmed.
- **Next prompt:** `problem · visit 1`
- **Model calls:** none
- **Decision:** `calling` / `confirm_visit` / `CONFIRMED` — Customer confirmed the visit (key 1); slot 10-12 is booked

#### Step 3 — say "What is the visit charge?"

- **Graph nodes:** `detail` → `faq`
- **Agent reply:** The visit charge is Rs 199. It covers the technician's visit and inspection of the appliance.
- **Next prompt:** `problem · visit 1`
- **Model calls:** 1
  - **LLM call `FaqAnswer`** (faq_answer) · model `fake-deterministic` · prompt `v2` · attempts `1` · outcome `ok` · 199.384 ms
    - parsed: `{"answered": true, "answer": "The visit charge is Rs 199. It covers the technician's visit and inspection of the appliance."}`
- **FAQ retrieval:** kind `answered` · answered `True` · retrieved `visit_charge (1.0), fee_emergency (0.5712), cancellation_policy (0.4009)` · reply: The visit charge is Rs 199. It covers the technician's visit and inspection of the appliance.
- **Decision:** `detail` / `customer_question` / `FAQ_QUESTION` — Customer asked: "What is the visit charge?"
- **Decision:** `faq` / `faq_answered` / `FAQ_ANSWERED` — Answered "What is the visit charge?" from FAQ entries visit_charge, fee_emergency, cancellation_policy

#### Step 4 — say "the drum is not spinning"

- **Graph nodes:** `detail`
- **Agent reply:** —
- **Next prompt:** `landmark · visit 1`
- **Model calls:** 1
  - **LLM call `Extraction`** (extraction) · model `fake-deterministic` · prompt `v2` · attempts `1` · outcome `ok` · 14.04 ms
    - parsed: `{"intent": "unclear", "appliance": null, "problem": "the drum is not spinning", "landmark": null, "preferred_slot": null, "slot_certainty": null, "urgent": false, "urgency_reason": null, "language": "en"}`
- **Decision:** `detail` / `save_problem` / `PROBLEM_SAVED` — Problem recorded: "the drum is not spinning"

#### Step 5 — say "near the SBI ATM"

- **Graph nodes:** `detail`
- **Agent reply:** —
- **Next prompt:** `confirm_slot · visit 1`
- **Model calls:** 1
  - **LLM call `Extraction`** (extraction) · model `fake-deterministic` · prompt `v2` · attempts `1` · outcome `ok` · 2.387 ms
    - parsed: `{"intent": "unclear", "appliance": null, "problem": null, "landmark": "near the SBI ATM", "preferred_slot": null, "slot_certainty": null, "urgent": false, "urgency_reason": null, "language": "en"}`
- **Decision:** `detail` / `save_landmark` / `LANDMARK_SAVED` — Landmark recorded: "near the SBI ATM"

#### Step 6 — key `1`

- **Graph nodes:** `detail` → `advance`
- **Agent reply:** Thank you. Your visit is confirmed for tomorrow, 10 am to 12 pm. Our technician will come with your details. Goodbye.
- **Next prompt:** `menu · visit 2`
- **Model calls:** none
- **Decision:** `detail` / `call_completed` / `VISIT_CONFIRMED` — Call complete: visit confirmed for slot 10-12 with problem and landmark saved
- **Decision:** `calling` / `start_call` / `START_CALL` — Calling Ramesh Iyer about tomorrow's fridge visit (10 am to 12 pm); do-not-call checked

### Handoffs

No handoffs.

### Database effect

| Visit | Customer | Visit status | Active slot | Schedule status | Problem | Landmark |
|---|---|---|---|---|---|---|
| 1 | Asha Verma | confirmed | 10-12 with technician 1 | booked | the drum is not spinning | near the SBI ATM |
| 2 | Ramesh Iyer | pending | 10-12 with technician 2 | held | — | — |

- MongoDB: transcripts 1, extractions 2, decision_logs 8, write failures 0.
- Extraction record (visit 1): attempts `1`, failed `False`, errors `—`
- Extraction record (visit 1): attempts `1`, failed `False`, errors `—`

## Trace 2 — INJECTED failure: model timeout, one retry, human handoff

> **INJECTED failure: LLM_FAULT=timeout was set on purpose with the test switch; the timeout is not a live provider outage. The keypad still worked, the model call failed, was retried once, then the call was handed to a human.**

| Field | Value |
|---|---|
| Kind | `injected_failure` |
| Run name | `shramii-injected-timeout-failure` |
| Run ID | `trace-injected-timeout` |
| Injected fault | `timeout` |
| Model | `fake-deterministic` (backend `fake`) · prompt `v2` |
| Embeddings | `hash` · `hash-ngram-v1` · 21 FAQ entries |
| LangSmith URL | [https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-b67c-7661-a730-02ae1a0cfbfc?poll=true](https://aws.smith.langchain.com/o/085fdfbb-e5c0-4867-905e-67ee5c3b2c38/projects/p/fca0305e-38c4-42fa-95f0-e5cfe9de95f9/r/01a2bbb2-b67c-7661-a730-02ae1a0cfbfc?poll=true) |
| LangSmith status | LangSmith tracing enabled; run URL captured from the root run. |
| Local JSON backup | `docs/traces/injected_failure_trace.json` |

### Graph steps, model calls and decisions

#### Step 1 — _(start run)_

- **Graph nodes:** `load_day` → `advance`
- **Agent reply:** —
- **Next prompt:** `menu · visit 1`
- **Model calls:** none
- **Decision:** `calling` / `start_call` / `START_CALL` — Calling Asha Verma about tomorrow's washing machine visit (10 am to 12 pm); do-not-call checked

#### Step 2 — key `1`

- **Graph nodes:** `calling`
- **Agent reply:** Thank you, your visit for tomorrow, 10 am to 12 pm, is confirmed.
- **Next prompt:** `problem · visit 1`
- **Model calls:** none
- **Decision:** `calling` / `confirm_visit` / `CONFIRMED` — Customer confirmed the visit (key 1); slot 10-12 is booked

#### Step 3 — say "the drum is not spinning"

- **Graph nodes:** `detail` → `advance`
- **Agent reply:** Sorry, I am having trouble understanding right now. I have passed your case to a person from our team who will call you back. Goodbye.
- **Next prompt:** `menu · visit 2`
- **Model calls:** 1
  - **LLM call `Extraction`** (extraction) · model `fake-deterministic` · prompt `v2` · attempts `2` · outcome `unavailable_after_retry` · 0.171 ms
    - error: `attempt 1: ModelTimeoutError: Injected timeout (LLM_FAULT=timeout)`
    - error: `attempt 2: ModelTimeoutError: Injected timeout (LLM_FAULT=timeout)`
- **Decision:** `detail` / `handoff_model_failed` / `MODEL_UNAVAILABLE` — Model timeout/bad output failed after retry; confirmed booking kept and handed to a human
- **Decision:** `calling` / `start_call` / `START_CALL` — Calling Ramesh Iyer about tomorrow's fridge visit (10 am to 12 pm); do-not-call checked

### Handoffs

| Visit | Priority | Reason code | Agent | Status | Reason |
|---|---|---|---|---|---|
| 1 | normal | MODEL_UNAVAILABLE | detail | open | Model failed after one retry (attempt 1: ModelTimeoutError: Injected timeout (LLM_FAULT=timeout)); confirmed booking kept, needs a human |

### Database effect

| Visit | Customer | Visit status | Active slot | Schedule status | Problem | Landmark |
|---|---|---|---|---|---|---|
| 1 | Asha Verma | needs_human | 10-12 with technician 1 | booked | — | — |
| 2 | Ramesh Iyer | pending | 10-12 with technician 2 | held | — | — |

- MongoDB: transcripts 1, extractions 1, decision_logs 4, write failures 0.
- Extraction record (visit 1): attempts `2`, failed `True`, errors `attempt 1: ModelTimeoutError: Injected timeout (LLM_FAULT=timeout); attempt 2: ModelTimeoutError: Injected timeout (LLM_FAULT=timeout)`

## What the two traces prove

- **Success:** LangGraph routes `load_day → advance → calling → detail → calling → advance`; the LangChain extraction calls and the grounded FAQ answer call succeed; `visit_charge` retrieval returns the Rs 199 answer; visit 1 ends `confirmed` with problem and landmark saved and its 10-12 slot booked.
- **Injected failure:** the keypad input (`key 1`) works with the model down; the next speech turn makes the extraction call fail with the injected timeout, the gateway retries once (two attempts recorded), then hands the visit to a human with the one-line reason `MODEL_UNAVAILABLE`, keeping the confirmed booking and moving to visit 2.
