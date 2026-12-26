"""Bounded, provider-independent assembly of STT segments into command turns.

Times are monotonic milliseconds in the worker clock. A final STT segment is not a
completed turn; a quiet period and the incomplete-fragment guard must both pass.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from uuid import uuid4
import re


_START = re.compile(r"^(?:please\s+)?(?:add|create|make|connect|link|move|put|place|delete|remove|rename|undo|redo|clear|arrange|generate|no|actually)\b", re.I)
_INCOMPLETE = re.compile(
    r"^(?:"
    r"(?:please\s+)?(?:wait|no|actually|sorry)"
    r"|(?:please\s+)?(?:add|create|make|connect|link|move|put|place|delete|remove|rename|color|colour)(?:\s+(?:the|a|an|this|that|my))?"
    r"|.*\b(?:to|above|below|before|after|under|and|with|of)"
    r")$",
    re.I,
)
_CORRECTION_LEAD_IN = re.compile(r"^(?:please\s+)?(?:wait|no|actually|sorry)$", re.I)
_TRAILING_PUNCT = re.compile(r"[.,!?;:]+$")
_STRATEGIES = ("fixed", "short", "adaptive", "vad_adaptive")

_COMPLETE_PATTERNS = (
    re.compile(r"^(?:please\s+)?(?:undo|redo)(?:\s+(?:undo|redo|that|it))?$", re.I),
    re.compile(r"^(?:please\s+)?(?:add|create)\s+(?:an?\s+|the\s+)?[a-z0-9][a-z0-9._-]*(?:\s+[a-z0-9][a-z0-9._-]*){0,2}$", re.I),
    re.compile(r"^(?:please\s+)?(?:connect|link)\s+[^,;]+\s+to\s+[^,;]+$", re.I),
    re.compile(r"^(?:please\s+)?(?:move|place|put)\s+[^,;]+\s+(?:above|below|left of|right of|to the left of|to the right of|before|after)\s+[^,;]+$", re.I),
    re.compile(r"^(?:please\s+)?(?:make|color|colour)\s+[^,;]+\s+(?:red|blue|green|orange|purple|pink|yellow|gray|grey|rectangle|ellipse|oval|diamond|cylinder)$", re.I),
    re.compile(r"^(?:please\s+)?(?:rename|call)\s+[^,;]+\s+(?:to|as)\s+[^,;]+$", re.I),
    re.compile(r"^(?:wait[,\s]+)?(?:no|actually|sorry)[.,\s]+use\s+[^,;]+\s+instead$", re.I),
    re.compile(r"^(?:please\s+)?(?:clear|arrange|organize|organise|review|analyze|analyse)\s+(?:this|the|my)\s+(?:diagram|canvas|architecture|layout)$", re.I),
    re.compile(r"^(?:yes|yeah|yep|confirm|ok|okay|correct|sure|cancel|never\s*mind|skip|this one|first one|second one|third one)$", re.I),
)


def _strip_trailing_punct(text: str) -> str:
    return _TRAILING_PUNCT.sub("", text.strip()).strip()


def is_incomplete_fragment(text: str) -> bool:
    cleaned = _strip_trailing_punct(text)
    if not cleaned:
        return True
    return bool(_INCOMPLETE.match(cleaned))


def is_complete_command(text: str) -> bool:
    """Deterministic zero-LLM completeness classifier used by adaptive endpointing."""
    cleaned = _strip_trailing_punct(text)
    if not cleaned or is_incomplete_fragment(cleaned):
        return False
    # Multi-clause lists or qualifiers keep the longer ambiguous endpointing window.
    if "," in text or re.search(r"\b(?:and|which|that|because|while|then)\b", cleaned, re.I):
        return False
    words = cleaned.split()
    if len(words) > 8:
        return False
    if any(pattern.fullmatch(cleaned) for pattern in _COMPLETE_PATTERNS):
        return True
    # Short 1-2 word clarification answers (e.g. "Frontend", "Auth Service", "keep raisins").
    if len(words) <= 2 and re.fullmatch(r"[a-z0-9][a-z0-9._-]*(?:\s+[a-z0-9][a-z0-9._-]*)?", cleaned, re.I):
        return True
    return False


@dataclass(frozen=True)
class TurnConfig:
    endpoint_ms: int = 900
    continuation_ms: int = 4000
    max_turn_ms: int = 30000
    max_segments: int = 64
    seen_segment_limit: int = 256
    max_transcript_chars: int = 1000
    strategy: str = "fixed"
    complete_endpoint_ms: int = 350
    ambiguous_endpoint_ms: int = 900

    def __post_init__(self):
        if not (100 <= self.endpoint_ms <= 10000 and self.endpoint_ms < self.continuation_ms <= 30000):
            raise ValueError("Invalid endpointing delays")
        if self.strategy not in _STRATEGIES:
            raise ValueError(f"Invalid endpointing strategy: {self.strategy}")
        if not (100 <= self.complete_endpoint_ms <= self.ambiguous_endpoint_ms <= self.continuation_ms):
            raise ValueError("Invalid adaptive endpointing thresholds")
        if not (self.continuation_ms <= self.max_turn_ms <= 120000):
            raise ValueError("Invalid maximum turn duration")
        if not (1 <= self.max_segments <= 256 and self.max_segments <= self.seen_segment_limit <= 4096):
            raise ValueError("Invalid segment bounds")
        if not (100 <= self.max_transcript_chars <= 8000):
            raise ValueError("Invalid transcript bound")


class TurnAssembler:
    def __init__(self, session_id: str, project_id: str, config: TurnConfig = TurnConfig()):
        self.session_id, self.project_id, self.config = session_id, project_id, config
        self.sequence = 0
        self.stream_epoch = 0
        self.closed = False
        self._seen: set[tuple[int, str]] = set()
        self._seen_order: deque[tuple[int, str]] = deque()
        self._parts: list[dict] = []
        self._last_final_ms: float | None = None
        self._speech_start_ms: float | None = None
        self._speech_end_ms: float | None = None
        self._speaking = False
        self._awaiting = False
        self._interim = ""

    def _event(self, kind: str, **fields) -> dict:
        self.sequence += 1
        return {"version": 1, "kind": kind, "sessionId": self.session_id,
                "projectId": self.project_id, "sequence": self.sequence, **fields}

    def _text(self) -> str:
        return " ".join(p["text"] for p in self._parts).strip()

    def accept_interim(self, text: str, now_ms: float) -> list[dict]:
        if self.closed or not text.strip() or text == self._interim:
            return []
        self._interim = text.strip()[:self.config.max_transcript_chars]
        return [self._event("interim", text=self._interim)]

    def speech_started(self, now_ms: float) -> list[dict]:
        if self.closed:
            return []
        if self._speech_start_ms is None:
            self._speech_start_ms = now_ms
        self._speech_end_ms = None
        self._speaking = True
        self._awaiting = False
        return [self._event("user_speaking")]

    def speech_ended(self, now_ms: float) -> None:
        if not self.closed and self._speech_start_ms is not None:
            self._speech_end_ms = now_ms
            self._speaking = False

    def accept_final(self, segment_id: str | None, text: str, now_ms: float,
                     start_ms: float | None = None, end_ms: float | None = None,
                     recognition_ms: float | None = None, stream_epoch: int | None = None) -> list[dict]:
        if self.closed or not text.strip():
            return []
        epoch = self.stream_epoch if stream_epoch is None else stream_epoch
        if epoch != self.stream_epoch:
            return []
        key = (epoch, segment_id) if segment_id else None
        if key and key in self._seen:
            return []
        if key:
            self._seen.add(key)
            self._seen_order.append(key)
            while len(self._seen_order) > self.config.seen_segment_limit:
                self._seen.discard(self._seen_order.popleft())
        if self._parts and len(self._parts) >= self.config.max_segments:
            self._clear()
            return [self._event("turn_dropped", reason="segment_limit")]
        if (self._parts and self._speech_start_ms is not None
                and now_ms - self._speech_start_ms > self.config.max_turn_ms):
            self._clear()
            return [self._event("turn_dropped", reason="duration_limit")]
        clean = " ".join(text.split())
        if len(clean) + len(self._text()) > self.config.max_transcript_chars:
            self._clear()
            return [self._event("turn_dropped", reason="text_limit")]
        if (
            self._awaiting
            and _START.match(clean)
            and (
                not _CORRECTION_LEAD_IN.match(_strip_trailing_punct(self._text()))
                or _CORRECTION_LEAD_IN.match(_strip_trailing_punct(clean.split()[0]))
            )
        ):
            self._clear()
        if self._speech_start_ms is None:
            self._speech_start_ms = start_ms if start_ms is not None else now_ms
        part = {"segmentId": segment_id, "text": clean, "startMs": start_ms,
                "endMs": end_ms, "recognitionMs": recognition_ms}
        self._parts.append(part)
        self._last_final_ms = now_ms
        self._speaking = False
        self._awaiting = False
        self._interim = ""
        return [self._event("final_segment", text=clean, segmentId=segment_id)]

    def _effective_endpoint_ms(self, text: str, speech_end_observed: bool) -> int:
        strategy = self.config.strategy
        if strategy == "fixed":
            return self.config.endpoint_ms
        if strategy == "short":
            return min(self.config.endpoint_ms, self.config.complete_endpoint_ms)
        complete = is_complete_command(text)
        if strategy == "adaptive":
            return self.config.complete_endpoint_ms if complete else self.config.ambiguous_endpoint_ms
        # vad_adaptive: shave 100 ms when an acoustic speech-end boundary was actually observed.
        if speech_end_observed and complete:
            return max(200, self.config.complete_endpoint_ms - 100)
        return self.config.complete_endpoint_ms if complete else self.config.ambiguous_endpoint_ms

    def tick(self, now_ms: float) -> list[dict]:
        if self.closed or self._speaking or not self._parts or self._last_final_ms is None:
            return []
        delay = now_ms - self._last_final_ms
        text = self._text()
        parts = list(self._parts)
        speech_end_observed = self._speech_end_ms is not None or any(p["endMs"] is not None for p in parts)
        incomplete = is_incomplete_fragment(text)
        threshold = self._effective_endpoint_ms(text, speech_end_observed)
        if delay < threshold:
            return []
        if incomplete and delay < self.config.continuation_ms:
            if not self._awaiting:
                self._awaiting = True
                return [self._event("awaiting_continuation", text=text)]
            return []
        if incomplete:
            self._clear()
            return [self._event("turn_dropped", reason="incomplete_fragment")]
        turn = self._event("turn", turnId=str(uuid4()), text=text,
                           segmentIds=[p["segmentId"] for p in parts if p["segmentId"]],
                           startMs=next((p["startMs"] for p in parts if p["startMs"] is not None), self._speech_start_ms),
                           endMs=next((p["endMs"] for p in reversed(parts) if p["endMs"] is not None), self._speech_end_ms if self._speech_end_ms is not None else self._last_final_ms),
                           recognitionMs=next((p["recognitionMs"] for p in reversed(parts) if p["recognitionMs"] is not None), self._last_final_ms),
                           speechEndObserved=speech_end_observed,
                           reason=f"endpoint_{self.config.strategy}")
        self._clear()
        return [turn]

    def reset_stream(self) -> None:
        """Provider segment IDs can restart after reconnect; preserve pending text."""
        self.stream_epoch += 1
        self._interim = ""

    def close(self) -> None:
        self.closed = True
        self._clear()
        self._seen.clear()
        self._seen_order.clear()

    def _clear(self) -> None:
        self._parts = []
        self._last_final_ms = None
        self._speech_start_ms = None
        self._speech_end_ms = None
        self._speaking = False
        self._awaiting = False
        self._interim = ""
