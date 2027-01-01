"""
SDI output end to end, with the card replaced by sinks that accept exactly what
the card's own elements advertise. Needs GStreamer but no driver, card or GPU.
"""
import time

import gi
import pytest
gi.require_version('Gst', '1.0')
from gi.repository import Gst

from microcaption.caption.burnin import BurnInCaptions
from microcaption.io.egress import CaptionInjector, EgressPipeline, sdi_index

Gst.init(None)

DELAY_MS = 800


def test_sdi_addresses():
    assert sdi_index('sdi://2') == 2
    assert sdi_index('SDI://0/') == 0
    for other in ('', 'sdi://', 'sdi://x', 'sdi://1?a', 'rtmp://a/sdi://1'):
        assert sdi_index(other) is None


def test_burnt_in_captions_are_refused():
    with pytest.raises(ValueError):
        EgressPipeline('sdi://0', 'sdi://1', {}, burnin=BurnInCaptions())


@pytest.fixture(scope='module')
def clip(tmp_path_factory):
    """Three seconds of 720p60 with a moving ball and a tone."""
    path = tmp_path_factory.mktemp('sdi') / 'clip.mkv'
    p = Gst.parse_launch(
        'videotestsrc num-buffers=180 pattern=ball '
        '! video/x-raw,format=I420,width=1280,height=720,framerate=60/1 '
        '! jpegenc ! queue ! m.  '
        'audiotestsrc num-buffers=144 samplesperbuffer=1000 '
        '! audio/x-raw,format=S16LE,rate=48000,channels=2 ! queue ! m.  '
        f'matroskamux name=m ! filesink location={path}')
    p.set_state(Gst.State.PLAYING)
    msg = p.get_bus().timed_pop_filtered(
        60 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    p.set_state(Gst.State.NULL)
    assert msg is not None and msg.type == Gst.MessageType.EOS
    return path


class _CardStandIn(EgressPipeline):
    """Swaps the card's elements for appsinks limited to those elements' caps."""

    def _make_sdi_sinks(self):
        real = super()._make_sdi_sinks()
        accepts = [el.get_static_pad('sink').query_caps(None) for el in real]
        self.out = {'video': [], 'audio': [], 'cc': []}

        picture = Gst.Bin.new('card-picture')
        gate = Gst.ElementFactory.make('capsfilter')
        gate.set_property('caps', accepts[0])
        split = Gst.ElementFactory.make('ccextractor')
        video = self._recorder('video')
        for el in (gate, split, video):
            picture.add(el)
        gate.link(split)
        split.get_static_pad('src').link(video.get_static_pad('sink'))

        def on_pad(_el, pad):
            cc = self._recorder('cc')
            picture.add(cc)
            cc.sync_state_with_parent()
            pad.link(cc.get_static_pad('sink'))
        split.connect('pad-added', on_pad)
        picture.add_pad(Gst.GhostPad.new('sink', gate.get_static_pad('sink')))

        sound = self._recorder('audio')
        sound.set_property('caps', accepts[1])
        return picture, sound

    def _recorder(self, name):
        sink = Gst.ElementFactory.make('appsink')
        sink.set_property('emit-signals', True)
        sink.set_property('async', False)
        sink.connect('new-sample', self._keep, self.out[name], name)
        return sink

    @staticmethod
    def _keep(sink, kept, name):
        s = sink.emit('pull-sample')
        buf = s.get_buffer()
        size = buf.get_size()
        keep = name == 'cc' or len(kept) == 30
        kept.append({
            'caps': s.get_caps().to_string(),
            'time': s.get_segment().to_running_time(
                Gst.Format.TIME, buf.pts) / Gst.SECOND,
            'size': size,
            'data': buf.extract_dup(0, size) if keep else b'',
        })
        return Gst.FlowReturn.OK


@pytest.fixture(scope='module')
def played(clip):
    injector = CaptionInjector({})
    eg = _CardStandIn(f'file://{clip}', 'sdi://1',
                      {'caption_delay_ms': DELAY_MS}, injector=injector)
    ended = []
    eg.set_end_callback(ended.append)
    injector.push_text('alpha bravo', 0.5, 2.0)
    eg.start()
    deadline = time.time() + 40
    while not ended and time.time() < deadline:
        time.sleep(0.05)
    eg.stop()
    assert ended == ['eos']
    return eg.out


def _packet(frame):
    """(framerate code, [(cc_type, byte, byte)]) from one frame's packet."""
    data = frame['data']
    assert data[:2] == b'\x96\x69' and data[2] == len(data)
    assert sum(data) % 256 == 0
    at = 7 + (5 if data[4] & 0x80 else 0)
    assert data[at] == 0x72
    n = data[at + 1] & 0x1F
    cc = data[at + 2:at + 2 + 3 * n]
    return data[3] >> 4, [
        (cc[i] & 3, cc[i + 1] & 0x7F, cc[i + 2] & 0x7F)
        for i in range(0, len(cc), 3) if cc[i] & 4]


def test_picture_is_1080i5994(played):
    video = played['video']
    for part in ('1920', '1080', 'interleaved', '30000/1001', 'UYVY'):
        assert part in video[10]['caps']
    assert 80 <= len(video) <= 95   # 3 s at 29.97
    steps = [b['time'] - a['time'] for a, b in zip(video[2:], video[3:])]
    assert all(0.030 < s < 0.037 for s in steps)


def test_fields_carry_separate_motion(played):
    frame = played['video'][30]['data']
    row = 1920 * 2
    differ = [frame[y * row:(y + 1) * row] != frame[(y + 1) * row:(y + 2) * row]
              for y in range(0, 1080, 2)]
    assert sum(differ) > 20


def test_sound_reaches_the_card(played):
    audio = played['audio']
    assert 'S16LE' in audio[0]['caps'] and 'rate=(int)48000' in audio[0]['caps']
    assert sum(a['size'] for a in audio) >= 2.8 * 48000 * 4
    assert abs(audio[0]['time'] - played['video'][0]['time']) < 0.1


def test_every_frame_carries_a_caption_packet(played):
    assert abs(len(played['cc']) - len(played['video'])) <= 1
    assert 'format=(string)cdp' in played['cc'][0]['caps']
    for frame in played['cc']:
        rate, pairs = _packet(frame)
        assert rate == 4                                # 29.97
        # At most one CC1 pair a frame, the rate CEA-608 allows.
        assert [t for t, _, _ in pairs] in ([], [0])


def test_words_line_up_with_the_picture(played):
    start = played['video'][0]['time']
    text, seen = '', {}
    for frame in played['cc']:
        for kind, a, b in _packet(frame)[1]:
            if kind == 0 and a >= 0x20:
                text += ''.join(chr(c) for c in (a, b) if c >= 0x20)
        for word in ('alpha', 'bravo'):
            if word in text:
                seen.setdefault(word, frame['time'] - start)
    assert 0.5 <= seen['alpha'] <= 1.0
    assert 1.25 <= seen['bravo'] <= 1.7
