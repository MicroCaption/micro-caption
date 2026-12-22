"""
Finds which lexicon phrases the speech model mishears, by saying them to it.

Every phrase is spoken in short sentences by several synthetic voices and
transcribed without help. Phrases that always come out right need no boosting,
and each one left out is one less chance to bend an ordinary word. The rest are
transcribed again with boosting on to show what it repairs.
"""

import json
import os
import subprocess
import wave

import numpy as np

from .build import _flat, save

SENTENCES = ['We have an update tonight on {}, and then we will move on.',
             'Thank you. The next item is about {}.',
             'I had a question for {} about the schedule.']
VOICES = [3, 60, 271]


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


def _score(backend, clips: dict[str, list[str]]) -> dict[str, dict]:
    """How many clips of each phrase were written correctly, and a wrong example."""
    result = {}
    for phrase, paths in clips.items():
        right, wrong = 0, ''
        for path in paths:
            text = backend.transcribe(_read(path))
            if _flat(phrase) in _flat(text):
                right += 1
            else:
                wrong = wrong or text
        result[phrase] = {'right': right, 'wrong': wrong}
    return result


def _phrases(lexicon: dict) -> list[str]:
    return list(dict.fromkeys(s['text'] for t in lexicon['terms'] for s in t['say']))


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
    before = {}
    if os.path.exists(saved):
        with open(saved, encoding='utf-8') as f:
            before = json.load(f)
    before.update(_score(backend, {p: c for p, c in clips.items() if p not in before}))
    with open(saved, 'w', encoding='utf-8') as f:
        json.dump(before, f)
    missed = [p for p in phrases if before[p]['right'] < len(VOICES)]
    backend.boost(missed)
    after = _score(backend, clips)
    backend.unload()

    for term in lexicon['terms']:
        for form in term['say']:
            text = form['text']
            form['boost'] = text in missed
            form['heard'] = f"{before[text]['right']}/{len(VOICES)}"
            form['heard_boosted'] = f"{after[text]['right']}/{len(VOICES)}"
    save(path, lexicon)

    total = len(phrases) * len(VOICES)
    summary = {
        'phrases': len(phrases), 'boosted_phrases': len(missed), 'clips': total,
        'right_before': sum(r['right'] for r in before.values()),
        'right_after': sum(r['right'] for r in after.values()),
        'made_worse': [p for p in phrases if after[p]['right'] < before[p]['right']],
        'examples': [[p, before[p]['wrong'], after[p]['wrong']] for p in missed]}
    with open(os.path.join(cache, 'hear.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in summary.items() if k != 'examples'}, indent=1))
