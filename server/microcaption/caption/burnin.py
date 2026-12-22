"""
Burnt-in (open) caption text for the relay.

Collects committed ASR fragments with their audio times and answers "what
should be on screen at stream time T?" as a word-by-word roll-up. The egress
pipeline holds the picture back by a fixed delay, so a fragment normally arrives
before its picture does and each word appears as it is spoken. If ASR is slower
than the delay, words appear late at a capped rate rather than being lost.
"""
import bisect
import itertools
import re
import threading
from typing import List, Tuple

_SOUND = re.compile(r'^\[.*\]$')


class BurnInCaptions:
    def __init__(self, config: dict = None) -> None:
        cfg = config or {}
        self._rows = int(cfg.get('rows', 2))
        self._max_chars = int(cfg.get('max_chars', 32))
        self._hold = float(cfg.get('hold_sec', 4.0))
        self._min_gap = 1.0 / float(cfg.get('max_words_per_sec', 8.0))
        self._lock = threading.Lock()
        self._pending: List[Tuple[float, int, str, bool]] = []
        self._seq = itertools.count()
        self._lines: List[str] = []
        self._break_next = False
        self._last_word_at = float('-inf')

    def set_max_chars(self, n: int) -> None:
        """Row width for words from now on; rows already shown keep theirs."""
        with self._lock:
            self._max_chars = n

    def push(self, text: str, start: float, end: float) -> None:
        """Queue a fragment spoken from *start* to *end* (stream seconds)."""
        text = ' '.join((text or '').split())
        if not text:
            return
        # A sound caption ([APPLAUSE]) stays whole and gets a row to itself.
        sound = bool(_SOUND.match(text))
        words = [text] if sound else text.split(' ')
        step = max(0.0, end - start) / len(words)
        with self._lock:
            for i, word in enumerate(words):
                bisect.insort(self._pending,
                              (start + i * step, next(self._seq), word, sound))

    def text_at(self, now: float) -> str:
        """Rows to show at stream time *now*. Call once per output frame."""
        with self._lock:
            if (self._pending and self._pending[0][0] <= now
                    and now - self._last_word_at >= self._min_gap):
                _, _, word, sound = self._pending.pop(0)
                self._append(word, sound)
                self._last_word_at = now
            elif self._lines and now - self._last_word_at > self._hold:
                self._lines = []
            return '\n'.join(self._lines)

    def _append(self, word: str, own_row: bool) -> None:
        if (self._lines and not own_row and not self._break_next
                and len(self._lines[-1]) + 1 + len(word) <= self._max_chars):
            self._lines[-1] += ' ' + word
        else:
            self._lines = (self._lines + [word])[-self._rows:]
        self._break_next = own_row
