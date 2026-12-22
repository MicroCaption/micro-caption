"""
Puts local names into a transcript without disturbing the rest of it.

Favouring the lexicon's names makes the speech model hear them better, but it
also changes ordinary words nearby. So each stretch of audio is decoded twice,
plain and favoured, and only one kind of difference is taken from the favoured
version: a whole lexicon name that sounds like the words it replaces.
Everything else stays exactly as the plain version has it.
"""

import re
from difflib import SequenceMatcher

# How alike two readings must sound, from 0 to 1. "David" and "Davidson" score
# 0.75, "commission" and "Commissioner of Revenue" 0.62.
MIN_ALIKE = 0.82
# Enough for a name that is all over the town's documents, such as the town's own.
MIN_ALIKE_COMMON = 0.6
WORD_LIST = '/usr/share/dict/words'
_LONGEST = 14    # words; a longer stretch of disagreement is left alone

Word = tuple[str, float, float]      # text, start, end

_SOUNDS = [('chr', 'kr'), ('tch', 'C'), ('sch', 'sk'), ('ch', 'C'), ('sh', 's'), ('ph', 'f'), ('gh', 'g'),
           ('ck', 'k'), ('th', 't'), ('wr', 'r'), ('kn', 'n'), ('qu', 'k'), ('x', 'ks')]
_CLASS = str.maketrans({'q': 'k', 'z': 's', 'd': 't', 'b': 'p', 'v': 'f', 'j': 'g'})


def _bare(word: str) -> str:
    word = re.sub(r"[^\w']", '', word.lower().replace('’', "'")).strip("'")
    return word.removesuffix("'s")


def sound(text: str) -> str:
    """A rough consonant outline: "Biome" and "Byam" are both "pm"."""
    text = re.sub(r'[^a-z0-9]', '', text.lower())
    for spelling, code in _SOUNDS:
        text = text.replace(spelling, code)
    text = re.sub(r'c(?=[eiy])', 's', text).replace('c', 'k').replace('C', 'c')
    text = text.translate(_CLASS)
    vowel = 'a' if text[:1] in tuple('aeiou') else ''
    text = re.sub(r'[aeiouywh]', '', text)
    return vowel + re.sub(r'(.)\1+', r'\1', text)


def alike(one: str, two: str) -> float:
    a, b = sound(one), sound(two)
    if not a or not b:
        return 0.0
    if min(len(a), len(b)) <= 2:        # too short for "nearly" to mean anything
        return float(a == b)
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def dictionary() -> set[str]:
    """English words and common first names, as the word list writes them."""
    with open(WORD_LIST, encoding='utf-8') as f:
        return set(f.read().split())


class NameMerger:
    """
    `common` holds the names that need less proof. `known` is the dictionary: a
    lone word found in it was probably meant, so it takes more to replace.
    """

    def __init__(self, names: list[str], common: list[str], known: set[str]) -> None:
        self._known = known
        self._common = {self._split(name) for name in common}
        self._names: dict[str, list[tuple[str, ...]]] = {}
        for words in map(self._split, names):
            if words:
                self._names.setdefault(words[0], []).append(words)
        for same_start in self._names.values():
            same_start.sort(key=len, reverse=True)

    @staticmethod
    def _split(name: str) -> tuple[str, ...]:
        return tuple(w for w in map(_bare, name.split()) if w)

    def _find(self, words: list[str]) -> list[tuple[int, int]]:
        """Where names stand in a list of bare words; the longest name wins."""
        found, at = [], 0
        while at < len(words):
            for name in self._names.get(words[at], ()):
                if tuple(words[at:at + len(name)]) == name:
                    found.append((at, at + len(name)))
                    at += len(name)
                    break
            else:
                at += 1
        return found

    def swaps(self, plain: list[Word], favoured: list[Word]) -> list[tuple[int, int, list[Word]]]:
        """Runs of plain words to replace: (from, to, new words), in order."""
        a, b = [_bare(w[0]) for w in plain], [_bare(w[0]) for w in favoured]
        if a == b:
            return []
        # For every favoured word, the plain words it may stand for.
        reach: list[tuple[int, int, bool]] = [(0, 0, False)] * len(b)
        for op, a0, a1, b0, b1 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            for j in range(b0, b1):
                reach[j] = ((a0 + j - b0, a0 + j - b0 + 1, True) if op == 'equal'
                            else (a0, a1, False))
        taken = {i for lo, hi in self._find(a) for i in range(lo, hi)}
        result, done = [], 0
        for b0, b1 in self._find(b):
            if all(reach[j][2] for j in range(b0, b1)):
                continue                            # both versions agree
            span = self._best_span(plain, a, b[b0:b1], reach[b0], reach[b1 - 1], done, taken)
            if span is None:
                continue
            lo, hi = span
            start, end = plain[lo][1], plain[hi - 1][2]
            step = (end - start) / (b1 - b0)
            result.append((lo, hi, [
                (favoured[j][0], start + (j - b0) * step, start + (j - b0 + 1) * step)
                for j in range(b0, b1)]))
            done = hi
        return result

    def merge(self, plain: list[Word], favoured: list[Word]) -> list[Word]:
        result, done = [], 0
        for lo, hi, words in self.swaps(plain, favoured):
            result += plain[done:lo] + words
            done = hi
        return result + plain[done:]

    def _best_span(self, plain: list[Word], a: list[str], name: list[str], first: tuple,
                   last: tuple, done: int, taken: set[int]) -> tuple[int, int] | None:
        """The run of plain words that sounds most like the name, if any does."""
        if last[1] - first[0] > _LONGEST:
            return None
        starts = [first[0]] if first[2] else range(first[0], first[1])
        ends = [last[1]] if last[2] else range(last[0] + 1, last[1] + 1)
        need = MIN_ALIKE_COMMON if tuple(name) in self._common else MIN_ALIKE
        best, best_score = None, 0.0
        for lo in starts:
            for hi in ends:
                if lo < done or hi <= lo:
                    continue
                # Judge only the words that change, not the ones both share.
                head = tail = 0
                shared = min(hi - lo, len(name))
                while head < shared and a[lo + head] == name[head]:
                    head += 1
                while tail < shared - head and a[hi - 1 - tail] == name[-1 - tail]:
                    tail += 1
                old, new = range(lo + head, hi - tail), name[head:len(name) - tail]
                # A name the plain version already has is never overwritten.
                if any(i in taken for i in old):
                    continue
                score = alike(''.join(a[i] for i in old), ''.join(new))
                if score < need or score <= best_score:
                    continue
                if len(old) == 1:
                    if a[old[0]] + 's' == ''.join(new) or a[old[0]] == ''.join(new) + 's':
                        continue                    # "Adam" is not "Adams"
                    if not head and not tail and self._meant(plain[old[0]][0], score, new):
                        continue
                best, best_score = (lo, hi), score
        return best

    def _meant(self, word: str, score: float, new: list[str]) -> bool:
        """
        True if a lone word should stand because it is a real one. It may still
        go if it sounds the same and isn't a known name: "Biome" for "Byam", but
        not "Dale" for "Daley".
        """
        text = re.sub(r"[^\w']", '', word).removesuffix("'s")
        if text not in self._known and text.lower() not in self._known:
            return False
        return not (score == 1.0 and len(new) == 1 and (text.islower() or text not in self._known))
