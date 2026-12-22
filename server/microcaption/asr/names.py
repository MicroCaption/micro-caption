"""
Corrects local names in finished words, using a town's lexicon.

The speech model spells names it doesn't know by ear: "Lime Corry" for Lime
Quarry, "Curlin" for Kurland. This looks for words that sound like a lexicon
name and puts the name there. It works on text only, so it costs no GPU time.

A wrong name on screen is worse than a misspelled one, so ordinary words are
hard to replace, and names on tonight's agenda or all over the town's documents
need less proof than the thousands of others.
"""

import json
import os
import re
from difflib import SequenceMatcher
from functools import lru_cache

WORD_LIST = '/usr/share/dict/words'
_LONGEST = 5            # words in a stretch that a name may replace
_ALIKE = 0.8            # how alike they must sound, from 0 to 1
_ALIKE_TOWN = 0.6       # for names in half of the documents, so the town's own
_ALIKE_ROAD = 0.9       # next to a word that many names share, like "Road"
_COMMON, _TOWN = 0.1, 0.5
_MANY = 30              # names that share a word, from where it proves little

Word = tuple[float, float, str]      # start, end, text

_SOUNDS = [('chr', 'kr'), ('tch', 'C'), ('sch', 'sk'), ('ch', 'C'), ('sh', 's'),
           ('ph', 'f'), ('gh', 'g'), ('ck', 'k'), ('th', 't'), ('wr', 'r'), ('kn', 'n'),
           ('qu', 'k'), ('x', 'ks')]
_CLASS = str.maketrans({'q': 'k', 'z': 's', 'd': 't', 'b': 'p', 'v': 'f', 'j': 'g'})
# Letters whose names are easily mistaken for each other in an acronym.
_LETTERS = ['BCDEGPTVZ', 'MN', 'FSX', 'AJK', 'IY', 'QU']


def _bare(word: str) -> str:
    word = re.sub(r"[^\w']", '', word.replace('’', "'")).strip("'")
    return re.sub(r"'s$", '', word, flags=re.IGNORECASE)


@lru_cache(maxsize=50_000)
def sound(text: str) -> str:
    """A rough consonant outline: "Corry" and "Quarry" are both "kr"."""
    text = re.sub(r'[^a-z0-9]', '', text.lower())
    for spelling, code in _SOUNDS:
        text = text.replace(spelling, code)
    text = re.sub(r'c(?=[eiy])', 's', text).replace('c', 'k').replace('C', 'c')
    text = text.translate(_CLASS)
    vowel = 'a' if text[:1] in tuple('aeiou') else ''
    text = re.sub(r'[aeiouywh]', '', text)
    return vowel + re.sub(r'(.)\1+', r'\1', text)


@lru_cache(maxsize=50_000)
def alike(one: str, two: str) -> float:
    a, b = sound(one), sound(two)
    if not a or not b or a[0] != b[0]:
        return 0.0
    if min(len(a), len(b)) <= 2:        # too short for "nearly" to mean anything
        return float(a == b)
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _spelled_alike(one: str, two: str) -> float:
    """sound() ignores vowels, so "Dracid" is "Tree City" to it. This isn't fooled."""
    return SequenceMatcher(None, one, two, autojunk=False).ratio()


def _acronyms_alike(one: str, two: str) -> bool:
    """One letter apart, by letters that sound the same: MSPA and MSBA."""
    if len(one) != len(two) or len(one) < 3:
        return False
    wrong = [(a, b) for a, b in zip(one, two) if a != b]
    return len(wrong) == 1 and any(set(wrong[0]) <= set(group) for group in _LETTERS)


class NameFixer:
    """
    `names` maps each name to the share of the town's documents that has it.
    `agenda` holds the names on the agenda of the meeting being captioned.
    """

    def __init__(self, names: dict[str, float], agenda: list[str], known: set[str]) -> None:
        self._known = known
        self._share: dict[tuple[str, ...], float] = {}
        self._text: dict[tuple[str, ...], list[str]] = {}
        self._loose = {tuple(w.lower() for w in map(_bare, name.split()) if w)
                       for name, share in names.items() if share >= _TOWN}
        for name, share in [*names.items(), *((name, 1.0) for name in agenda)]:
            key = tuple(w.lower() for w in map(_bare, name.split()) if w)
            if key:
                self._share[key] = max(share, self._share.get(key, 0.0))
                self._text.setdefault(key, name.split())
        self._agenda = {tuple(w.lower() for w in map(_bare, n.split()) if w) for n in agenda}
        self._first = {key for key, share in self._share.items()
                       if share >= _COMMON or key in self._agenda}
        self._by_word: dict[str, list[tuple[str, ...]]] = {}
        self._by_sound: dict[str, list[tuple[str, ...]]] = {}
        for key in self._share:
            self._by_sound.setdefault(sound(''.join(key)), []).append(key)
            if len(key) > 1:
                for word in set(key):
                    self._by_word.setdefault(word, []).append(key)
        self._starts: dict[str, list[tuple[str, ...]]] = {}
        for key in sorted(self._share, key=len, reverse=True):
            self._starts.setdefault(key[0], []).append(key)

    def _is_known(self, text: str) -> bool:
        """
        Is this an ordinary word? The word list lacks many, like "stormwater" and
        "pollinators", but the speech model writes what it takes for a name with a
        capital. So an unknown word counts as a misheard name only with one.
        """
        if re.search(r'\w\.\w', text):                     # a web address
            return True
        for word in re.split(r'[-/]', text):
            word = re.sub(r"'(?:ll|d|ve|re|t)$", '', _bare(word))
            if not (len(word) < 2 or word[0].isdigit() or word.islower()
                    or word in self._known or word.lower() in self._known):
                return False
        return True

    def _right_already(self, words: list[str]) -> set[int]:
        taken: set[int] = set()
        for at, word in enumerate(words):
            for name in self._starts.get(word, ()):
                if tuple(words[at:at + len(name)]) == name:
                    taken.update(range(at, at + len(name)))
                    break
        return taken

    def swaps(self, words: list[Word]) -> list[tuple[int, int, list[Word]]]:
        """What to replace: (from, to, new words), in order, never overlapping."""
        raw = [_bare(w[2]) for w in words]
        low = [w.lower() for w in raw]
        known = [self._is_known(w[2]) for w in words]
        taken = self._right_already(low)
        found = []
        for lo in range(len(words)):
            for hi in range(lo + 1, min(lo + _LONGEST, len(words)) + 1):
                # Names don't run across the end of a sentence.
                if hi - lo > 1 and re.search(r'[.?!]\W*$', words[hi - 2][2]):
                    break
                best = self._best(words, raw, low, known, lo, hi, taken)
                if best:
                    found.append((*best, lo, hi))
        result: list[tuple[int, int, list[Word]]] = []
        used: set[int] = set()
        for _, name, lo, hi in sorted(found, key=lambda f: (f[0][2], f[0]), reverse=True):
            if used.isdisjoint(range(lo, hi)):
                used.update(range(lo, hi))
                result.append((lo, hi, self._write(name, words[lo:hi])))
        return sorted(result, key=lambda r: r[0])

    def fix(self, words: list[Word]) -> list[Word]:
        result, done = [], 0
        for lo, hi, new in self.swaps(words):
            result += words[done:lo] + new
            done = hi
        return result + words[done:]

    def _best(self, words, raw, low, known, lo, hi, taken):
        """The best name for words[lo:hi] as (rank, name), or None."""
        candidates = set(self._by_sound.get(sound(''.join(low[lo:hi])), ()))
        for word in low[lo:hi]:
            candidates.update(self._by_word.get(word, ()))
        if not all(known[lo:hi]):
            candidates |= self._first
        ranked = []
        for name in candidates:
            score = self._score(words, raw, low, known, lo, hi, name, taken)
            if score:
                shared = len(set(name) & set(low[lo:hi]))
                ranked.append(((shared, name in self._first, score, self._share[name]), name))
        if not ranked:
            return None
        ranked.sort(reverse=True)
        (*best, score, share), name = ranked[0]
        for (*other_best, other_score, other_share), other in ranked[1:]:
            # Two names fit equally well: only a much more used one may win.
            if (other_best == best and score - other_score < 0.05
                    and share < 3 * other_share and not set(other) >= set(name)):
                return None
        return ranked[0]

    def _score(self, words, raw, low, known, lo, hi, name, taken) -> float:
        """How well a name fits words[lo:hi]; 0 if the proof is too thin."""
        head = tail = 0
        shared = min(hi - lo, len(name))
        while head < shared and low[lo + head] == name[head]:
            head += 1
        while tail < shared - head and low[hi - 1 - tail] == name[-1 - tail]:
            tail += 1
        old, new = range(lo + head, hi - tail), name[head:len(name) - tail]
        if not old or not new or any(i in taken for i in old):
            return 0.0
        before, after = ''.join(low[i] for i in old), ''.join(new)
        if before == after:                     # "Lake view" and "Lakeview"
            return 0.0
        if before + 's' == after or before == after + 's':
            return 0.0                          # "Adam" is not "Adams"
        first = name in self._first
        text = self._text[name]
        if len(name) == 1 and text[0].isupper():        # acronyms go by letter
            return float(first and len(old) == 1 and raw[old[0]].isupper()
                         and _acronyms_alike(raw[old[0]], text[0]))
        if any(len(raw[i]) > 1 and raw[i].isupper() for i in old):
            return 0.0
        if any(re.search(r'[,;:]\W*$', words[i][2]) for i in old[:-1]):
            return 0.0                          # "criteria, i.e." is not one name
        # The rest of the name is proof, but "the" and "I" are not.
        rest = [w for w in (*name[:head], *name[len(name) - tail:])
                if len(w) > 2 and w not in ('the', 'and', 'for')]
        score, length = alike(before, after), len(sound(after))
        if score < _ALIKE_TOWN or _spelled_alike(before, after) < (0.4 if rest else 0.5):
            return 0.0
        if not rest and all(w in self._known or w.capitalize() in self._known for w in new):
            return 0.0      # the speech model can spell "Princeton" by itself
        listed = name in self._agenda
        if all(known[i] for i in old):
            # Real words: only next to the rest of the name, when written like a
            # name in mid-sentence, and with exactly the same sound.
            opens = old[0] == 0 or re.search(r'[.?!]\W*$', words[old[0] - 1][2])
            fits = rest and score == 1.0 and raw[old[0]][:1].isupper() and not (
                opens and not head)
            return score if fits else 0.0
        if any(known[i] for i in old):          # an ordinary word is in there too
            small = any(known[i] and raw[i].islower() for i in old)
            return score if score == 1.0 and (rest or listed or not small) else 0.0
        if name in self._loose:
            return score if score >= _ALIKE_TOWN else 0.0
        if first:
            return score if score >= _ALIKE else 0.0
        if rest:
            rare = any(len(self._by_word[w]) < _MANY for w in rest)
            return score if score >= (_ALIKE if rare else _ALIKE_ROAD) else 0.0
        return score if score == 1.0 and length >= 4 else 0.0

    def _write(self, name: tuple[str, ...], old: list[Word]) -> list[Word]:
        """The name, with the space, timing and closing punctuation of the old words."""
        text = list(self._text[name])
        last = old[-1][2].rstrip()
        end = re.search(r"(?:['’]s)?[^\w'’]*$", last, re.IGNORECASE)
        text[-1] += end.group() if end else ''
        start, stop = old[0][0], old[-1][1]
        step = (stop - start) / len(text)
        space = old[0][2][:len(old[0][2]) - len(old[0][2].lstrip())]
        return [(start + i * step, start + (i + 1) * step, (space if i == 0 else ' ') + word)
                for i, word in enumerate(text)]


def dictionary() -> set[str]:
    """English words and common first names, as the word list writes them."""
    with open(WORD_LIST, encoding='utf-8') as f:
        return {re.sub(r"'s$", '', w) for w in f.read().split()}


def agenda_path(lexicon_path: str) -> str:
    return os.path.splitext(lexicon_path)[0] + '.agenda.json'


def load_fixer(lexicon_path: str) -> NameFixer:
    with open(lexicon_path, encoding='utf-8') as f:
        lexicon = json.load(f)
    documents = len(lexicon['documents'])
    names = {form: term['documents'] / documents
             for term in lexicon['terms'] for form in term['say']}
    agenda = []
    if os.path.exists(agenda_path(lexicon_path)):
        with open(agenda_path(lexicon_path), encoding='utf-8') as f:
            agenda = json.load(f)['names']
    return NameFixer(names, agenda, dictionary())


def fixer_from_config(asr_config: dict) -> NameFixer | None:
    """
    The fixer for the configured ``asr.lexicon``; None when it is unset.

    Read afresh for every session, so a new agenda needs no restart. A missing
    or broken file costs the local names, never the captions.
    """
    path = asr_config.get('lexicon') or ''
    if not path:
        return None
    try:
        return load_fixer(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError) as exc:
        print(f'[Names] ⚠ cannot use {path} ({exc!r}); captioning without it')
        return None
