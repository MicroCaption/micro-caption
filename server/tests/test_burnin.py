"""Timing and layout of burnt-in captions (pure logic, no pipeline)."""
from microcaption.caption.burnin import BurnInCaptions


def run(cap, start, end, fps=30):
    """Step frame by frame; return [(time, text)] at each change."""
    out, last = [], ''
    for i in range(int(start * fps), int(end * fps) + 1):
        text = cap.text_at(i / fps)
        if text != last:
            out.append((i / fps, text))
            last = text
    return out


def test_words_appear_when_spoken():
    cap = BurnInCaptions()
    cap.push('one two three', 1.0, 4.0)
    assert run(cap, 0, 4) == [(1.0, 'one'), (2.0, 'one two'),
                              (3.0, 'one two three')]


def test_rolls_up_and_respects_width():
    cap = BurnInCaptions({'max_chars': 10, 'rows': 2})
    cap.push('aaaa bbbb cccc dddd eeee', 0, 5)
    frames = [t for _, t in run(cap, 0, 5)]
    assert frames[-1] == 'cccc dddd\neeee'
    assert all(len(l) <= 10 for t in frames for l in t.split('\n'))


def test_late_words_are_paced_not_lost():
    cap = BurnInCaptions({'max_words_per_sec': 5, 'max_chars': 80})
    cap.push('a b c d e', 0, 1)
    changes = run(cap, 10, 12)
    assert changes[-1][1] == 'a b c d e'
    gaps = [b[0] - a[0] for a, b in zip(changes, changes[1:])]
    assert min(gaps) >= 0.19


def test_clears_after_silence():
    cap = BurnInCaptions({'hold_sec': 2})
    cap.push('hello', 0, 1)
    assert run(cap, 0, 5)[-1][1] == ''


def test_sound_caption_gets_its_own_row():
    cap = BurnInCaptions()
    cap.push('thank you', 0, 1)
    cap.push('[AUDIENCE LAUGHTER]', 1.5, 2)
    cap.push('so', 2, 2.5)
    assert '[AUDIENCE LAUGHTER]\nso' in [t for _, t in run(cap, 0, 3)]
