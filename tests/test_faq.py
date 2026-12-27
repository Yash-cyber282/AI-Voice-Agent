"""FAQ / RAG tests: loading, retrieval in English and Hindi, refusal and retries."""

from __future__ import annotations

import pytest

from app.config import Settings
from app.llm.model import ModelGateway
from app.rag.faq import (
    FaqService,
    HashEmbedder,
    load_faq_entries,
    parse_faq_text,
)


def make_faq(fault: str = "none") -> FaqService:
    settings = Settings(llm_backend="fake", embedding_backend="hash", llm_fault=fault)
    gateway = ModelGateway(settings, fault=fault)
    return FaqService(gateway, settings)


def test_loads_all_entries_with_unique_ids() -> None:
    entries = load_faq_entries()
    assert len(entries) == 21
    ids = [entry.id for entry in entries]
    assert len(set(ids)) == len(ids)
    sources = {entry.source for entry in entries}
    assert sources == {"faq.md", "price_list.md"}
    by_id = {entry.id: entry for entry in entries}
    assert by_id["visit_charge"].question_hi
    assert by_id["visit_charge"].answer_hi


def test_parse_faq_text_requires_question_and_answer() -> None:
    text = (
        "## good\nQ: Question?\nA: First line\nwrapped line\n\n"
        "## incomplete\nQ: Only a question\n"
    )
    entries = parse_faq_text(text)
    assert [entry.id for entry in entries] == ["good"]
    assert entries[0].answer == "First line wrapped line"


def test_hash_embedder_is_deterministic_and_normalised() -> None:
    embedder = HashEmbedder()
    first = embedder.embed(["visit charge"])[0]
    second = embedder.embed(["visit charge"])[0]
    assert first == second
    assert len(first) == embedder.dim
    assert abs(sum(v * v for v in first) - 1.0) < 1e-9
    assert all(v == 0.0 for v in embedder.embed([""])[0])


@pytest.mark.parametrize(
    "question,expected_id",
    [
        ("What is the visit charge?", "visit_charge"),
        ("How can I pay?", "payment_methods"),
        ("Is there a warranty on the repair?", "warranty"),
        ("Which languages can I speak in?", "languages"),
        ("Can I reschedule my visit?", "reschedule_policy"),
        ("What if the technician is late?", "late_arrival"),
        ("How long does a visit take?", "visit_duration"),
        ("Do you charge extra for spare parts?", "fee_parts"),
        ("Is cancellation free?", "fee_cancellation"),
        ("How long does a refund take?", "fee_refund"),
        ("Will the technician carry an ID card?", "technician_id"),
        ("विज़िट का शुल्क क्या है?", "visit_charge"),
    ],
)
def test_retrieval_finds_the_right_entry(question: str, expected_id: str) -> None:
    faq = make_faq()
    results = faq.retrieve(question)
    assert results[0].id == expected_id
    assert results[0].score >= faq.min_score


def test_grounded_answer_comes_from_retrieved_entry() -> None:
    faq = make_faq()
    result = faq.answer_question("What is the visit charge?", "en")
    assert result.kind == "answered"
    assert result.answered is True and result.needs_handoff is False
    assert "Rs 199" in result.reply
    assert result.retrieved[0].id == "visit_charge"
    assert faq.gateway.structured_calls == 1


def test_hindi_question_gets_hindi_answer() -> None:
    faq = make_faq()
    result = faq.answer_question("विज़िट का शुल्क क्या है?", "hi")
    assert result.kind == "answered"
    assert "199" in result.reply
    assert "रुपये" in result.reply


def test_cost_question_is_refused_without_calling_the_model() -> None:
    faq = make_faq()
    result = faq.answer_question("What is the repair cost?", "en")
    assert result.kind == "cost_refusal"
    assert result.answered is False and result.needs_handoff is True
    assert result.reason_code == "COST_ESTIMATE_REFUSED"
    assert "cannot give you a repair estimate" in result.reply
    assert "199" not in result.reply
    assert faq.gateway.structured_calls == 0


def test_unknown_question_is_refused_with_handoff_reason() -> None:
    faq = make_faq()
    result = faq.answer_question("Do you fix submarines?", "en")
    assert result.kind == "not_found"
    assert result.answered is False and result.needs_handoff is True
    assert result.reason_code == "FAQ_NOT_FOUND"
    assert "do not have that information" in result.reply
    assert "submarines" in (result.handoff_reason or "")
    assert "below threshold" in (result.handoff_reason or "")
    assert faq.gateway.structured_calls == 0


def test_model_failure_refuses_and_opens_a_handoff() -> None:
    faq = make_faq(fault="timeout")
    result = faq.answer_question("What is the visit charge?", "en")
    assert result.kind == "model_failed"
    assert result.answered is False and result.needs_handoff is True
    assert result.reason_code == "FAQ_MODEL_UNAVAILABLE"
    assert len(result.model_errors) == 2
    assert "Injected timeout" in result.model_errors[0]
    assert "could not check that information" in result.reply
    assert faq.gateway.structured_calls == 2


def test_first_timeout_recovers_on_retry() -> None:
    faq = make_faq(fault="first_timeout")
    result = faq.answer_question("What is the visit charge?", "en")
    assert result.kind == "answered"
    assert faq.gateway.structured_calls == 2


def test_describe_exposes_backend_and_threshold() -> None:
    info = make_faq().describe()
    assert info["entries"] == 21
    assert info["embedding_backend"] == "hash"
    assert info["llm_backend"] == "fake"
    assert info["min_score"] == 0.42


def test_auto_without_sentence_transformers_falls_back_to_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.rag.faq as faq_module

    def boom(model_name: str):  # type: ignore[no-untyped-def]
        raise ImportError("sentence-transformers not installed")

    monkeypatch.setattr(faq_module, "E5Embedder", boom)
    settings = Settings(llm_backend="fake", embedding_backend="auto")
    faq = FaqService(ModelGateway(settings, fault="none"), settings)
    assert faq.embedder.backend == "hash"
    assert faq.fallback_reason and "hash embedder" in faq.fallback_reason
    assert faq.answer_question("What is the visit charge?", "en").kind == "answered"


def test_explicit_e5_without_dependency_fails_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.rag.faq as faq_module

    def boom(model_name: str):  # type: ignore[no-untyped-def]
        raise ImportError("sentence-transformers not installed")

    monkeypatch.setattr(faq_module, "E5Embedder", boom)
    settings = Settings(llm_backend="fake", embedding_backend="e5")
    with pytest.raises(RuntimeError, match="EMBEDDING_BACKEND=e5"):
        FaqService(ModelGateway(settings, fault="none"), settings)
