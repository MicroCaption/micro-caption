"""Timing and layout of burnt-in captions (pure logic, no pipeline)."""
import pytest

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


def test_layout_can_change_live():
    cap = BurnInCaptions({'max_chars': 32})
    cap.push('aaaa bbbb cccc', 0, 1)
    run(cap, 0, 1)
    cap.set_layout(2, 9)
    assert cap.text_at(1) == 'aaaa bbbb\ncccc'
    cap.push('dddd eeee ffff', 1, 2)
    assert run(cap, 1, 2.5)[-1][1] == 'cccc dddd\neeee ffff'


def test_nothing_is_wider_than_a_row():
    cap = BurnInCaptions()
    cap.set_layout(3, 12)
    cap.push('[AUDIENCE LAUGHTER]', 0, 1)
    cap.push('telecommunications', 1, 2)
    assert all(len(l) <= 12 for _, t in run(cap, 0, 3) for l in t.split('\n'))


def test_caption_box_stays_usable_and_inside_the_picture():
    pytest.importorskip('gi')
    from microcaption.io.egress import EgressPipeline
    eg = EgressPipeline('sdi://0', '/tmp/x.ts', {}, burnin=BurnInCaptions())
    assert eg.set_caption_style(size=20, x=5, y=50, w=60, h=30) == {
        'size': 20, 'x': 5, 'y': 50, 'w': 60, 'h': 30}
    st = eg.set_caption_style(size=99, x=95, y=-5, w=1, h=1)
    assert st['size'] == 32 and st['y'] == 0
    assert st['w'] > 50 and st['h'] > 14          # room for one readable row
    assert st['x'] + st['w'] <= 100.01
    with pytest.raises(ValueError):
        eg.set_caption_style(x=float('nan'))
