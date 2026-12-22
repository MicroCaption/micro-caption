"""
Town lexicon: the local names the speech model should listen for.

A lexicon is a JSON file written by ``tools/lexicon`` (one per town, in
``config/lexicons``). It holds every name found, but only the ``live`` part is
used here: the names to listen for, those common enough to need less proof, and
the strength that did best in the hearing test.
"""

import json


def load_live(path: str) -> dict:
    """Return {'phrases': [...], 'common': [...], 'strength': x}, ready for ParakeetBackend."""
    with open(path, encoding='utf-8') as f:
        live = json.load(f)['live']
    return {'phrases': [str(p) for p in live['phrases']],
            'common': [str(p) for p in live['common']],
            'strength': float(live['strength'])}


def live_from_config(asr_config: dict) -> dict:
    """
    The live part of the configured ``asr.lexicon``; {} when it is unset.

    A missing, broken or untested file costs the local names, never the captions.
    """
    path = asr_config.get('lexicon') or ''
    if not path:
        return {}
    try:
        live = load_live(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f'[Lexicon] ⚠ cannot use {path} ({exc!r}); captioning without it')
        return {}
    print(f"[Lexicon] {len(live['phrases'])} phrases from {path}")
    return live
