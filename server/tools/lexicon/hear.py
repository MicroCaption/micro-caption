"""
Chooses how strongly to listen for a town's names, by saying them to the model.

A sample of names is spoken in short sentences by several synthetic voices and
transcribed without help, then at several strengths, exactly as the live
captions would do it. The strength that repairs most while spoiling least wins
and is checked on names that had no part in the choice. If it is not a clear
gain there too, nothing goes live.
"""

import json
import os
import random
import subprocess
import wave

import numpy as np

from .build import _flat, save

SENTENCES = ['We have an update tonight on {}, and then we will move on.',
             'Thank you. The next item is about {}.',
             'I had a question for {} about the schedule.']
VOICES = [3, 60, 271]
STRENGTHS = [0.5, 0.75, 1.0, 1.5]
CHOOSE, CHECK = 300, 1200      # names used to choose, and to check the choice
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
    def text(path):
        audio = _read(path)
        words = backend.transcribe_words(audio)
        if backend.merger is not None:
            words = backend.merger.merge(words, backend.favoured_words(audio))
        return ''.join(w[0] for w in words)
    return {phrase: [text(path) for path in paths] for phrase, paths in clips.items()}


def _common(lexicon: dict) -> list[str]:
    """Names found in a tenth of the town's documents, or more."""
    enough = len(lexicon['documents']) / 10
    return [s for t in lexicon['terms'] if t['documents'] >= enough for s in t['say']]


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


def _samples(phrases: list[str]) -> tuple[list[str], list[str]]:
    mixed = random.Random(608).sample(phrases, len(phrases))
    return mixed[:CHOOSE], mixed[CHOOSE:CHOOSE + CHECK]


def _phrases(lexicon: dict) -> list[str]:
    return list(dict.fromkeys(s for t in lexicon['terms'] for s in t['say']))


def speak(path: str, cache: str) -> None:
    """Make the clips ahead of time. Uses the processor only, not the GPU."""
    with open(path, encoding='utf-8') as f:
        choose, check = _samples(_phrases(json.load(f)))
    _speak(choose + check, os.path.join(cache, 'clips'))


def hear(path: str, cache: str, parakeet: dict) -> None:
    from microcaption.asr.parakeet_backend import ParakeetBackend
    with open(path, encoding='utf-8') as f:
        lexicon = json.load(f)
    phrases = _phrases(lexicon)
    common = _common(lexicon)
    choose, check = _samples(phrases)
    clips = _speak(choose + check, os.path.join(cache, 'clips'))
    backend = ParakeetBackend(parakeet)
    backend.load()
    before = _transcribe(backend, clips)

    trials = []
    for strength in STRENGTHS:
        backend.boost(phrases, strength, common)
        result = compare(before, _transcribe(backend, {p: clips[p] for p in choose}))
        trials.append({'strength': strength, **result})
        print(trials[-1])
    best = max(trials, key=lambda t: t['gain'])
    backend.boost(phrases, best['strength'], common)
    after = _transcribe(backend, {p: clips[p] for p in check})
    backend.unload()

    checked = compare(before, after)
    live = {'phrases': [], 'common': [], 'strength': 0.0}
    if min(best['gain'], checked['gain']) > 0:
        live = {'phrases': phrases, 'common': common, 'strength': best['strength']}
    save(path, {**lexicon, 'live': live})
    summary = {
        'names': len(phrases), 'common': len(common), 'trials': trials, 'chosen': best['strength'],
        'live': bool(live['phrases']), 'check': checked,
        'check_clips': len(check) * len(VOICES),
        'check_right_before': sum(_right(p, t) for p in check for t in before[p]),
        'check_right_after': sum(_right(p, t) for p in check for t in after[p])}
    with open(os.path.join(cache, 'hear.json'), 'w', encoding='utf-8') as f:
        json.dump({**summary, 'before': before, 'after': after}, f, indent=1, ensure_ascii=False)
    print(json.dumps(summary, indent=1))
