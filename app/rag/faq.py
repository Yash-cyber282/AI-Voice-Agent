"""FAQ retrieval and grounded answering.

The retriever reads ``data/faq.md`` and ``data/price_list.md`` (about twenty
small entries), embeds them in memory and returns the best matching entries.
Two embedding backends are supported:

* ``e5`` - ``intfloat/multilingual-e5-small`` through ``sentence-transformers``
  (Hindi and English, runs locally, optional dependency).
* ``hash`` - a deterministic hashed character n-gram embedder with no
  dependencies, used when E5 is not installed and in tests.

``EMBEDDING_BACKEND=auto`` tries E5 first and falls back to the hash embedder
with a clear note in :meth:`FaqService.describe`. The model only sees the
retrieved entries; refusal and handoff rules are plain Python and run before
any model call.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.config import DATA_DIR, Settings
from app.domain.messages import t
from app.domain.rules import is_cost_estimate_question
from app.domain.schemas import FaqAnswer
from app.llm.model import ModelGateway, ModelUnavailableError
from app.llm.prompts import build_faq_messages

logger = logging.getLogger(__name__)

FAQ_FILES = ("faq.md", "price_list.md")

_ENTRY_HEADER = re.compile(r"^##\s+([A-Za-z0-9_\-]+)\s*$")
_FIELD = re.compile(r"^([A-Za-z_]+):\s*(.*)$")

_STOPWORDS = {
    "a", "about", "an", "and", "are", "as", "at", "be", "by", "can", "could", "do", "does",
    "for", "from", "has", "have", "how", "i", "if", "in", "is", "it", "me", "my", "of",
    "on", "or", "our", "please", "should", "so", "tell", "that", "the", "their", "there",
    "these", "this", "to", "was", "we", "what", "when", "where", "which", "who", "why",
    "will", "with", "would", "you", "your",
    "kya", "hai", "hain", "ka", "ke", "ki", "ko", "se", "mein", "main", "par", "aur", "ya",
    "ho", "hoga", "hogi", "kar", "karna", "karte", "karta", "kab", "kaun", "kahan", "kaise",
    "kitna", "kitne", "mujhe", "mera", "meri", "aap", "aapka", "aapki", "liye",
}
# \w alone drops Devanagari combining vowel signs (matras), so the Devanagari
# block is added explicitly to keep Hindi words whole.
_WORD_RE = re.compile(r"[A-Za-z0-9\u0900-\u097F]+")


class Embedder(Protocol):
    name: str
    backend: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


# ---------------------------------------------------------------------------
# Embedders
# ---------------------------------------------------------------------------


def _tokenize(text: str) -> list[str]:
    """Words and character trigrams, minus common question stopwords."""
    lowered = text.lower()
    words = [w for w in _WORD_RE.findall(lowered) if w not in _STOPWORDS]
    tokens: list[str] = []
    for word in words:
        tokens.append(f"w:{word}")
        padded = f"<{word}>"
        for i in range(len(padded) - 2):
            tokens.append(f"c:{padded[i : i + 3]}")
    for first, second in zip(words, words[1:], strict=False):
        tokens.append(f"b:{first}_{second}")
    return tokens


class HashEmbedder:
    """Deterministic hashed n-gram embedder (no model download, no network)."""

    backend = "hash"
    name = "hash-ngram-v1"
    dim = 512

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in _tokenize(text):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0:
            return vector
        return [v / norm for v in vector]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]


class E5Embedder:
    """Local multilingual-e5-small embeddings through sentence-transformers."""

    backend = "e5"

    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer  # optional dependency

        self.name = model_name
        self._model = SentenceTransformer(model_name)
        self.dim = int(self._model.get_sentence_embedding_dimension())

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=True)
        return [[float(x) for x in row] for row in vectors]


def resolve_embedder(settings: Settings) -> tuple[Embedder, str | None]:
    """Return ``(embedder, fallback_reason)`` for the configured backend."""
    if settings.embedding_backend == "hash":
        return HashEmbedder(), None
    try:
        return E5Embedder(settings.embedding_model), None
    except Exception as exc:  # ImportError, download error, offline machine...
        if settings.embedding_backend == "e5":
            raise RuntimeError(
                f"EMBEDDING_BACKEND=e5 needs sentence-transformers and model "
                f"{settings.embedding_model}: {exc}"
            ) from exc
        reason = f"E5 unavailable ({type(exc).__name__}); using deterministic hash embedder"
        logger.warning(reason)
        return HashEmbedder(), reason


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


# ---------------------------------------------------------------------------
# Loading entries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FaqEntry:
    id: str
    source: str
    question: str
    question_hi: str
    answer: str
    answer_hi: str

    def question_for(self, language: str) -> str:
        return self.question_hi if language == "hi" and self.question_hi else self.question

    def answer_for(self, language: str) -> str:
        return self.answer_hi if language == "hi" and self.answer_hi else self.answer


def parse_faq_text(text: str, *, source: str = "faq.md") -> list[FaqEntry]:
    entries: list[FaqEntry] = []
    current: dict[str, str] | None = None
    entry_id: str | None = None

    def flush() -> None:
        nonlocal current, entry_id
        if entry_id and current and current.get("q") and current.get("a"):
            entries.append(
                FaqEntry(
                    id=entry_id,
                    source=source,
                    question=current.get("q", ""),
                    question_hi=current.get("q_hi", ""),
                    answer=current.get("a", ""),
                    answer_hi=current.get("a_hi", ""),
                )
            )
        current, entry_id = None, None

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("# "):
            continue
        header = _ENTRY_HEADER.match(line)
        if header:
            flush()
            entry_id = header.group(1)
            current = {}
            continue
        if current is None:
            continue
        field_match = _FIELD.match(line)
        if field_match:
            current[field_match.group(1).lower()] = field_match.group(2).strip()
        elif current:
            # A wrapped answer line continues the previous field.
            last_key = next(reversed(current))
            current[last_key] = f"{current[last_key]} {line}".strip()
    flush()
    return entries


def load_faq_entries(data_dir: Path | str = DATA_DIR) -> list[FaqEntry]:
    directory = Path(data_dir)
    entries: list[FaqEntry] = []
    for name in FAQ_FILES:
        path = directory / name
        if not path.exists():
            continue
        entries.extend(parse_faq_text(path.read_text(encoding="utf-8"), source=name))
    return entries


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


@dataclass
class RetrievedEntry:
    id: str
    score: float
    entry: FaqEntry


@dataclass
class FaqResult:
    """Outcome of one customer question."""

    question: str
    kind: str  # answered | cost_refusal | not_found | model_failed
    answered: bool
    reply: str
    needs_handoff: bool
    reason_code: str | None = None
    handoff_reason: str | None = None
    retrieved: list[RetrievedEntry] = field(default_factory=list)
    model_errors: list[str] = field(default_factory=list)
    backend: str = ""

    def to_document(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "kind": self.kind,
            "answered": self.answered,
            "reply": self.reply,
            "needs_handoff": self.needs_handoff,
            "reason_code": self.reason_code,
            "retrieved": [
                {"id": item.id, "score": round(item.score, 4)} for item in self.retrieved
            ],
            "model_errors": self.model_errors,
            "embedding_backend": self.backend,
        }


class FaqService:
    """Load FAQ entries into an in-memory vector store and answer questions."""

    def __init__(
        self,
        gateway: ModelGateway,
        settings: Settings | None = None,
        *,
        data_dir: Path | str = DATA_DIR,
        embedder: Embedder | None = None,
    ) -> None:
        self.gateway = gateway
        self.settings = settings or gateway.settings
        self.data_dir = Path(data_dir)
        self.entries = load_faq_entries(self.data_dir)
        if embedder is not None:
            self.embedder: Embedder = embedder
            self.fallback_reason: str | None = None
        else:
            self.embedder, self.fallback_reason = resolve_embedder(self.settings)
        self.top_k = int(self.settings.rag_top_k)
        if self.embedder.backend == "e5":
            self.min_score = float(self.settings.rag_min_score_e5)
            self._query_prefix = "query: "
            self._passage_prefix = "passage: "
        else:
            self.min_score = float(self.settings.rag_min_score_hash)
            self._query_prefix = ""
            self._passage_prefix = ""
        self._vectors: list[list[float]] = []
        self._index()

    # -- index --------------------------------------------------------------

    def _index(self) -> None:
        # Each field is embedded on its own and the best field match wins.
        # Embedding the English question together with its Hindi translation
        # would dilute a short Hindi query when the hash embedder is used; E5
        # benefits from the same split because queries and passages are prefixed
        # differently.
        self._vectors: list[dict[str, list[float]]] = []
        if not self.entries:
            return
        fields: list[tuple[str, list[str]]] = []
        flat_texts: list[str] = []
        for entry in self.entries:
            entry_fields = {
                "q_en": entry.question,
                "q_hi": entry.question_hi,
                "a_en": entry.answer,
                "a_hi": entry.answer_hi,
            }
            keys = [key for key, value in entry_fields.items() if value]
            fields.append(("entry", keys))
            flat_texts.extend(self._passage_prefix + entry_fields[key] for key in keys)
        vectors = self.embedder.embed(flat_texts)
        cursor = 0
        for _entry, keys in fields:
            self._vectors.append(dict(zip(keys, vectors[cursor : cursor + len(keys)], strict=True)))
            cursor += len(keys)

    # -- retrieval ----------------------------------------------------------

    def retrieve(self, question: str, *, top_k: int | None = None) -> list[RetrievedEntry]:
        if not self.entries:
            return []
        k = top_k or self.top_k
        query_vector = self.embedder.embed([self._query_prefix + question])[0]
        scored: list[RetrievedEntry] = []
        for entry, field_vectors in zip(self.entries, self._vectors, strict=False):
            best = max(
                (_cosine(query_vector, vector) for vector in field_vectors.values()),
                default=0.0,
            )
            scored.append(RetrievedEntry(id=entry.id, score=max(0.0, best), entry=entry))
        scored.sort(key=lambda item: (-item.score, item.id))
        return scored[:k]

    # -- answering ----------------------------------------------------------

    def answer_question(self, question: str, language: str = "en") -> FaqResult:
        """Answer from the FAQ, or refuse with a one-line handoff reason."""
        lang = language if language in ("en", "hi", "hinglish") else "en"
        text = " ".join(question.split())

        # 1. Repair-cost guard runs before retrieval and before any model call.
        if is_cost_estimate_question(text):
            return FaqResult(
                question=text,
                kind="cost_refusal",
                answered=False,
                reply=t("faq_cost", lang),
                needs_handoff=True,
                reason_code="COST_ESTIMATE_REFUSED",
                handoff_reason=(
                    'Customer asked for a repair cost estimate; agent refused to estimate '
                    f'and promised a callback ("{text[:140]}")'
                ),
                backend=self.embedder.backend,
            )

        # 2. Retrieve; below the threshold we refuse instead of guessing.
        retrieved = self.retrieve(text)
        best = retrieved[0] if retrieved else None
        if best is None or best.score < self.min_score:
            score_text = f"{best.score:.2f}" if best else "0.00"
            return FaqResult(
                question=text,
                kind="not_found",
                answered=False,
                reply=t("faq_not_found", lang),
                needs_handoff=True,
                reason_code="FAQ_NOT_FOUND",
                handoff_reason=(
                    f'FAQ has no answer for "{text[:120]}" (best score {score_text} '
                    f"below threshold {self.min_score:.2f})"
                ),
                retrieved=retrieved,
                backend=self.embedder.backend,
            )

        # 3. Grounded model answer over the retrieved entries only.
        context = [
            {"id": item.id, "answer": item.entry.answer_for(lang)}
            for item in retrieved
            if item.score >= self.min_score * 0.75
        ] or [{"id": best.id, "answer": best.entry.answer_for(lang)}]
        messages = build_faq_messages(text, context, language=lang)
        try:
            answer, _errors, _attempts = self.gateway.invoke_with_retry(
                FaqAnswer, messages, retries=1
            )
        except ModelUnavailableError as exc:
            return FaqResult(
                question=text,
                kind="model_failed",
                answered=False,
                reply=t("faq_model_failed", lang),
                needs_handoff=True,
                reason_code="FAQ_MODEL_UNAVAILABLE",
                handoff_reason=(
                    "Model failed twice while answering "
                    f'"{text[:120]}" ({exc.errors[0] if exc.errors else "unknown error"}); '
                    "customer question needs a human"
                ),
                retrieved=retrieved,
                model_errors=exc.errors,
                backend=self.embedder.backend,
            )

        cleaned = " ".join((answer.answer or "").split())
        if not answer.answered or not cleaned:
            return FaqResult(
                question=text,
                kind="not_found",
                answered=False,
                reply=t("faq_not_found", lang),
                needs_handoff=True,
                reason_code="FAQ_NOT_FOUND",
                handoff_reason=(
                    f"FAQ answer for \"{text[:120]}\" was empty or refused by the model; "
                    "customer question needs a human"
                ),
                retrieved=retrieved,
                backend=self.embedder.backend,
            )
        return FaqResult(
            question=text,
            kind="answered",
            answered=True,
            reply=cleaned,
            needs_handoff=False,
            retrieved=retrieved,
            backend=self.embedder.backend,
        )

    # -- visibility ---------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        return {
            "entries": len(self.entries),
            "files": list(FAQ_FILES),
            "embedding_backend": self.embedder.backend,
            "embedding_model": self.embedder.name,
            "fallback_reason": self.fallback_reason,
            "min_score": self.min_score,
            "top_k": self.top_k,
            "llm_backend": self.gateway.backend,
            "llm_model": self.gateway.model_name,
        }

    def ids(self) -> list[str]:
        return [entry.id for entry in self.entries]
