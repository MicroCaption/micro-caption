"""
Town lexicon: the local names the speech model should listen for.

A lexicon is a JSON file written by ``tools/lexicon`` (one per town, in
``config/lexicons``). Only terms marked ``boost`` are used live: the builder
marks those the speech model was found to mishear without help.
"""

import json


def load_phrases(path: str) -> list[str]:
    """Return the phrases to boost, in file order and without duplicates."""
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    phrases: dict[str, None] = {}
    for term in data['terms']:
        for form in term['say']:
            if form.get('boost'):
                phrases[form['text']] = None
    return list(phrases)


def phrases_from_config(asr_config: dict) -> list[str]:
    """
    Phrases for the configured ``asr.lexicon``; [] when it is unset.

    A missing or broken file costs the local names, never the captions.
    """
    path = asr_config.get('lexicon') or ''
    if not path:
        return []
    try:
        phrases = load_phrases(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f'[Lexicon] ⚠ cannot use {path} ({exc!r}); captioning without it')
        return []
    print(f'[Lexicon] {len(phrases)} phrases from {path}')
    return phrases
