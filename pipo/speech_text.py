"""Turn streamed LLM text into speakable sentences (incremental), stripping markdown."""

from __future__ import annotations

import re

_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.S)
_URL = re.compile(r"https?://\S+")
_MD = [
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"), (re.compile(r"__(.+?)__"), r"\1"), (re.compile(r"(?<!\w)\*(.+?)\*(?!\w)"), r"\1"),
    (re.compile(r"`([^`]+)`"), r"\1"), (re.compile(r"^\s{0,3}#{1,6}\s*", re.M), ""),
    (re.compile(r"^\s*[-*•]\s+", re.M), ""), (re.compile(r"^\s*\d+[.)]\s+", re.M), ""),
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"), (re.compile(r"[|]"), " "),
]
_SENTENCE_END = re.compile(r"(?<=[.!?:;])[\"')\]]*\s+|\n+")


def speakable(text: str) -> str:
    text = _CODE_BLOCK.sub(" (I've put the code on screen.) ", text)
    text = _URL.sub("", text)
    for pat, rep in _MD:
        text = pat.sub(rep, text)
    text = text.replace("°C", " degrees Celsius").replace("°F", " degrees Fahrenheit").replace("&", " and ")
    return " ".join(text.split())


class SentenceChunker:
    """Feed streamed text; get back complete sentences ready for TTS.

    The first chunk is released early (after ~min_first chars at a sentence/clause boundary) so speech
    starts quickly; later chunks are whole sentences.
    """

    def __init__(self, min_first: int = 20, min_next: int = 24) -> None:
        self.buf = ""
        self.min_first = min_first
        self.min_next = min_next
        self.emitted = 0
        self._in_code = False

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        while True:
            # Hold back while inside an unterminated code block.
            if self.buf.count("```") % 2 == 1:
                break
            minimum = self.min_first if self.emitted == 0 else self.min_next
            cut = None
            for m in _SENTENCE_END.finditer(self.buf):
                if m.end() >= minimum:
                    cut = m.end()
                    break
            if cut is None:
                break
            piece, self.buf = self.buf[:cut], self.buf[cut:]
            s = speakable(piece)
            if s:
                out.append(s)
                self.emitted += 1
        return out

    def flush(self) -> list[str]:
        s = speakable(self.buf)
        self.buf = ""
        return [s] if s else []
