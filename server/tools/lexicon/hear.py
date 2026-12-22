"""
Decides what the speech model should listen for, by saying every name to it.

Each phrase is spoken in short sentences by several synthetic voices and
transcribed without help. Favouring a name can also pull similar names towards
it, so several ways of helping are then tried on a sample that includes names
the model already knows. The way that repairs most while breaking least wins,
and is checked on every phrase. If none is a clear gain, nothing goes live.
"""

import json
import os
import random
import re
import subprocess
import wave

import numpy as np

from .build import _flat, ordinary_words, save

SENTENCES = ['We have an update tonight on {}, and then we will move on.',
             'Thank you. The next item is about {}.',
             'I had a question for {} about the schedule.']
VOICES = [3, 60, 271]
STRENGTHS = [0.3, 0.5, 0.75, 1.0]
SAMPLE = 300          # phrases used to choose; the rest check the choice
BREAKING_COSTS = 5    # a sentence spoiled on air is worse than a name still misspelled


def _read(path: str) -> np.ndarray:
    with wave.open(path) as wav:
        rate = wav.getframerate()
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
    audio = pcm.astype(np.float32) / 32768.0
    if rate != 16000:
        from scipy.signal import resample_poly
        audio = resample_poly(audio, 16000, rate).astype(np.float32)
    quiet = np.zeros(4800, dtype=np.float32)
    return np.concatenate([quiet, audio, quiet])


def _speak(phrases: list[str], folder: str) -> dict[str, list[str]]:
    os.makedirs(folder, exist_ok=True)
    jobs, clips = [], {}
    for phrase in phrases:
        clips[phrase] = []
        for sentence, voice in zip(SENTENCES, VOICES):
            name = _flat(phrase).strip().replace(' ', '-').replace("'", '')[:80]
            path = os.path.join(folder, f'{name}.{voice}.wav')
            clips[phrase].append(path)
            if not os.path.exists(path):
                jobs.append({'text': sentence.format(phrase), 'voice': voice, 'path': path})
    if jobs:
        print(f'Speaking {len(jobs)} clips')
        subprocess.run(
            ['uv', 'run', '--no-project', '--python', '3.12', '--with', 'piper-tts',
             'python', os.path.join(os.path.dirname(__file__), 'speak.py'), folder],
            input='\n'.join(json.dumps(j) for j in jobs), text=True, check=True)
    return clips


def _transcribe(backend, clips: dict[str, list[str]]) -> dict[str, list[str]]:
    return {phrase: [backend.transcribe(_read(path)) for path in paths]
            for phrase, paths in clips.items()}


def _right(phrase: str, text: str) -> bool:
    return _flat(phrase) in _flat(text)


def _rest_right(sentence: str, text: str) -> bool:
    """True if the words around the name are all there."""
    return all(_flat(part) in _flat(text) for part in sentence.split('{}') if _flat(part).strip())


def compare(before: dict, after: dict) -> dict:
    """
    Clips repaired and broken, over the phrases in `after`.

    A clip is also broken, whatever happened to the name, if the words around
    it were right and no longer are: favouring names can cut a sentence short.
    """
    fixed = lost = cut = 0
    for phrase, texts in after.items():
        for sentence, old, new in zip(SENTENCES, before[phrase], texts):
            was, now = _right(phrase, old), _right(phrase, new)
            if _rest_right(sentence, old) and not _rest_right(sentence, new):
                cut += 1
            elif was and not now:
                lost += 1
            elif now and not was:
                fixed += 1
    return {'fixed': fixed, 'name_lost': lost, 'sentence_cut': cut,
            'gain': fixed - BREAKING_COSTS * (lost + cut)}


def candidates(before: dict[str, list[str]], ordinary: set[str]) -> dict[str, list[str]]:
    """
    Three lists to try.

    missed   every phrase the model got wrong at least once
    all      every phrase, so that known names hold their ground too
    words    only the unusual words inside the missed phrases ("Vinal", not
             "Vinal Square"), so no common first word leads to a local name
    """
    missed = [p for p, texts in before.items() if not all(_right(p, t) for t in texts)]
    words: dict[str, None] = {}
    for phrase in missed:
        for word in re.findall(r"[^\W\d_][\w'’-]+", phrase):
            key = _flat(word).strip()
            if key not in ordinary and not all(_right(word, t) for t in before[phrase]):
                words[word] = None
    return {'missed': missed, 'all': list(before), 'words': list(words)}


def _phrases(lexicon: dict) -> list[str]:
    return list(dict.fromkeys(s for t in lexicon['terms'] for s in t['say']))


def speak(path: str, cache: str) -> None:
    """Make the clips ahead of time. Uses the processor only, not the GPU."""
    with open(path, encoding='utf-8') as f:
        _speak(_phrases(json.load(f)), os.path.join(cache, 'clips'))


def hear(path: str, cache: str, parakeet: dict) -> None:
    from microcaption.asr.parakeet_backend import ParakeetBackend
    with open(path, encoding='utf-8') as f:
        lexicon = json.load(f)
    phrases = _phrases(lexicon)
    clips = _speak(phrases, os.path.join(cache, 'clips'))
    backend = ParakeetBackend(parakeet)
    backend.load()

    saved = os.path.join(cache, 'heard-plain.json')   # lets a stopped run carry on
    before: dict[str, list[str]] = {}
    if os.path.exists(saved):
        with open(saved, encoding='utf-8') as f:
            before = json.load(f)
    before.update(_transcribe(backend, {p: c for p, c in clips.items() if p not in before}))
    with open(saved, 'w', encoding='utf-8') as f:
        json.dump(before, f)
    before = {p: before[p] for p in phrases}

    lists = candidates(before, ordinary_words())
    sample = random.Random(608).sample(phrases, min(SAMPLE, len(phrases)))
    trials = []
    for name, chosen in lists.items():
        for strength in STRENGTHS:
            if not chosen:
                continue
            backend.boost(chosen, strength)
            result = compare(before, _transcribe(backend, {p: clips[p] for p in sample}))
            trials.append({'list': name, 'phrases': len(chosen), 'strength': strength, **result})
            print(trials[-1])
    best = max(trials, key=lambda t: t['gain'], default={'gain': 0})

    summary: dict = {'phrases': len(phrases), 'sample': len(sample), 'trials': trials}
    if best['gain'] > 0:
        backend.boost(lists[best['list']], best['strength'])
        after = _transcribe(backend, clips)
        rest = {p: t for p, t in after.items() if p not in set(sample)}
        summary.update({
            'chosen': best, 'clips': len(phrases) * len(VOICES),
            'right_before': sum(_right(p, t) for p in phrases for t in before[p]),
            'right_after': sum(_right(p, t) for p in phrases for t in after[p]),
            'everything': compare(before, after), 'outside_sample': compare(before, rest)})
        with open(os.path.join(cache, 'heard-live.json'), 'w', encoding='utf-8') as f:
            json.dump(after, f, indent=1, ensure_ascii=False)
    backend.unload()

    live = {'phrases': [], 'strength': 0.0}
    if summary.get('outside_sample', {'gain': 0})['gain'] > 0:
        live = {'phrases': lists[best['list']], 'strength': best['strength']}
    save(path, {**lexicon, 'live': live})
    with open(os.path.join(cache, 'hear.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, indent=1, ensure_ascii=False)
    print(json.dumps({**summary, 'live_phrases': len(live['phrases'])}, indent=1))
