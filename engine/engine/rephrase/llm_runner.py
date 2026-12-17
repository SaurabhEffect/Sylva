"""The "rephrased" tier: readable paragraphs, optionally rewritten by a small local LLM."""

from __future__ import annotations
import logging
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from engine.errors import Cancelled, NotAvailableError, SylvaError, SylvaErrorCode
from engine.memory_saver import release_memory
from engine.rephrase.polish import join_paragraphs, paragraphs, polish_text

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are a careful transcript editor. Rewrite the user's text so it reads well: correct "
    "punctuation and capitalisation, natural sentence breaks, no stutters or repeated words. "
    "Keep every fact, name and number. Keep the original language and script: never translate, "
    "keep Hindi in Devanagari and Roman Hindi in Roman letters. Do not add, remove or summarise "
    "anything. Output only the rewritten text."
)
MAX_CHUNK_CHARS = 900
_DEVANAGARI = re.compile("[ऀ-ॿ]")
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)
_DIGITS = re.compile(r"\d+")
_SENTENCE_END = re.compile(r"(?<=[.!?।॥])\s+")


def _devanagari_share(text: str) -> float:
    letters = _LETTER.findall(text)
    return len(_DEVANAGARI.findall(text)) / len(letters) if letters else 0.0


def acceptable_rewrite(original: str, rewritten: str) -> bool:
    """Is ``rewritten`` plausibly a faithful edit of ``original``?"""
    if not rewritten or not rewritten.strip():
        return False
    ratio = len(rewritten) / max(1, len(original))
    if not 0.6 <= ratio <= 1.5:
        return False
    if abs(_devanagari_share(original) - _devanagari_share(rewritten)) > 0.25:
        return False
    return set(_DIGITS.findall(original)) <= set(_DIGITS.findall(rewritten))


def _clean_reply(reply: str) -> str:
    text = (reply or "").strip()
    lines = text.splitlines()
    if len(lines) > 1 and lines[0].rstrip().endswith(":"):
        text = "\n".join(lines[1:]).strip()  # "Here is the rewritten text:"
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'“”":
        text = text[1:-1].strip()
    return re.sub(r"\s*\n\s*", " ", text)


def split_for_model(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Cut ``text`` at sentence ends into pieces of at most ``limit`` characters."""
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(text):
        while len(sentence) > limit:  # a single endless sentence: cut at a space
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


class LocalRephraser:
    def __init__(
        self,
        model_path: str | Path | None = None,
        *,
        n_threads: int = 0,
        n_ctx: int = 2048,
        keep_loaded: bool = False,
    ):
        self.model_path = str(model_path) if model_path else None
        self.n_threads = n_threads
        self.n_ctx = n_ctx
        self.keep_loaded = keep_loaded
        self._llm = None
        self._loaded_path: str | None = None
        self.last_warnings: list[str] = []

    @property
    def model(self):
        """The loaded llama.cpp object (or ``None``); kept for older callers."""
        return self._llm

    @model.setter
    def model(self, value) -> None:
        self._llm = value
        if value is None:
            self._loaded_path = None

    @property
    def loaded(self) -> bool:
        return self._llm is not None

    @property
    def model_label(self) -> str:
        return (
            f"llama.cpp:{Path(self.model_path).name}" if self.model_path else "polish"
        )

    def _load(self):
        if self._llm is not None and self._loaded_path == self.model_path:
            return self._llm
        self.unload()
        path = Path(self.model_path or "")
        if not path.is_file():
            raise SylvaError(
                SylvaErrorCode.MODEL_MISSING,
                f"The language model file '{path}' was not found. Download it in Settings → Models or turn rephrasing by model off.",
                {"model": str(path)},
            )
        try:
            from llama_cpp import Llama
        except ImportError as error:
            raise NotAvailableError(
                "llama-cpp-python is not installed, so language-model rephrasing is unavailable "
                "(the rule-based rephrase still works). Install it with: pip install llama-cpp-python",
                {
                    "missing": "llama-cpp-python",
                    "install": "pip install llama-cpp-python",
                },
                error,
            ) from error
        logger.info("Loading language model %s", path.name)
        self._llm = Llama(
            model_path=str(path),
            n_ctx=self.n_ctx,
            n_threads=self.n_threads or None,
            n_batch=256,
            use_mmap=True,
            use_mlock=False,
            verbose=False,
        )
        self._loaded_path = self.model_path
        return self._llm

    def unload(self) -> None:
        was_loaded = self._llm is not None
        self._llm = None
        self._loaded_path = None
        if was_loaded:
            release_memory()
            logger.info("Language model unloaded")

    def _rewrite(self, text: str) -> str | None:
        llm = self._load()
        estimate = (
            int(len(text) / 2.0) + 48
        )  # tokens: conservative (Devanagari is token-hungry)
        reply = llm.create_chat_completion(
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            max_tokens=min(max(128, int(estimate * 1.4)), self.n_ctx - estimate - 160),
            temperature=0.2,
            top_p=0.9,
            repeat_penalty=1.1,
        )
        content = _clean_reply(reply["choices"][0]["message"]["content"])
        return content if acceptable_rewrite(text, content) else None

    def rephrase_segments(
        self,
        segments: Iterable[dict],
        language: str | None = None,
        *,
        cancelled: Callable[[], bool] | None = None,
        progress: Callable[[float, str], None] | None = None,
    ) -> list[dict]:
        """Paragraph segments (``start``, ``end``, ``text``, ``confidence``) for the rephrased tier."""
        self.last_warnings = []
        try:
            return self._rephrase_segments(
                segments, cancelled=cancelled, progress=progress
            )
        finally:
            if not self.keep_loaded:
                self.unload()

    def _rephrase_segments(
        self,
        segments: Iterable[dict],
        *,
        cancelled: Callable[[], bool] | None = None,
        progress: Callable[[float, str], None] | None = None,
    ) -> list[dict]:
        result = paragraphs(segments)
        if not self.model_path or not result:
            return result
        rejected = 0
        try:
            for index, item in enumerate(result):
                if cancelled is not None and cancelled():
                    raise Cancelled()
                if progress:
                    progress(
                        index / len(result),
                        f"Rewriting paragraph {index + 1} of {len(result)}",
                    )
                pieces = split_for_model(item["text"])
                rewritten: list[str] = []
                for piece in pieces:
                    better = self._rewrite(piece)
                    if better is None:
                        rejected += 1
                    rewritten.append(better or piece)
                item["text"] = polish_text(" ".join(rewritten))
        except Cancelled:
            raise
        except SylvaError:
            raise
        except Exception as error:
            logger.warning("Language-model rephrase stopped early: %s", error)
            self.last_warnings.append(
                f"The language model failed ({error}); the rest uses rule-based polish."
            )
        if rejected:
            self.last_warnings.append(
                f"{rejected} rewrite(s) by the language model looked unreliable and were replaced by the polished original."
            )
        return result

    def rephrase(self, text: str, language: str | None = None) -> str:
        """Rephrase a plain string (older API): paragraphs separated by a blank line."""
        merged: list[dict] = []
        warnings: list[str] = []
        try:
            for part in re.split(r"\n\s*\n", text):
                if part.strip():
                    self.last_warnings = []
                    merged.extend(
                        self._rephrase_segments(
                            [{"start": 0.0, "end": 0.0, "text": part}]
                        )
                    )
                    warnings.extend(self.last_warnings)
        finally:
            self.last_warnings = warnings
            if not self.keep_loaded:
                self.unload()
        return join_paragraphs(merged)
