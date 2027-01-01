"""
RTMP egress — re-mux a decoded A/V source back out with embedded CEA-608/708
closed captions in the H.264 SEI (the form YouTube Live ingests).

    source URI ──→ uridecodebin ──┬─ video → cccombiner → x264enc → h264parse ─┐
                                  │              ▲                              ├─ flvmux → sink
                                  └─ audio → voaacenc → aacparse ──────────────┘
    captions: CaptionInjector → appsrc → ccconverter → closedcaption/x-cea-708,cc_data
                                                          → cccombiner.caption

Recipe notes (proven in server/scratch/egress_spike.py):
  • Encoder MUST be x264enc — vah264enc can't link the caption pad.
  • cccombiner's caption pad must be fed format=cc_data (NOT cdp); x264enc only
    writes the A53/GA94 caption SEI from cc_data metas.
  • One CEA-608 byte-pair per video frame, PTS-aligned via a video pad probe so
    captions never drift from the picture.

An ``sdi://N`` destination skips the encoder: picture and sound go out of a
DeckLink card, with the captions as CEA-708 CDP packets in the VANC.
"""
import bisect
import collections
import itertools
import math
import queue as _queue
import re
import threading
import time
import urllib.parse
from fractions import Fraction
from typing import List, Optional, Tuple

import numpy as np

import gi
gi.require_version('Gst', '1.0')
gi.require_version('GstVideo', '1.0')
from gi.repository import Gst, GstVideo, GLib

from ..caption.burnin import BurnInCaptions
from ..caption.packetizer_608 import FRAME_NULL
from ..caption.rollup_608 import RollUp608Encoder, EDM
from .base import AudioChunk

_ASR_SAMPLE_RATE = 16000

# SDI output is always 1080i59.94, the US broadcast HD format. One 608 pair per
# frame at 29.97 is also exactly the rate CEA-608 is defined at.
_SDI_MODE = '1080i5994'
_SDI_RATE = Fraction(30000, 1001)
_SDI_CC_LINE = 9   # VANC line for caption packets (SMPTE ST 334-1)


def sdi_index(uri: str) -> Optional[int]:
    """The DeckLink sub-device in ``sdi://N``, or None if it isn't one."""
    m = re.fullmatch(r'sdi://(\d+)/?', (uri or '').strip(), re.IGNORECASE)
    return int(m[1]) if m else None


# ══════════════════════════════════════════════════════════════════════════════
# Caption bridge (M2)
# ══════════════════════════════════════════════════════════════════════════════
class CaptionInjector:
    """
    Turns caption *text* into a frame-paced CEA-608 byte-pair stream fed into a
    GStreamer ``cccombiner`` via ``appsrc``.

    Thread model: ``push_lines()`` is called from the ASR/assembler thread and
    only enqueues bytes.  A dedicated **pacer thread** (started with the
    pipeline) drains exactly one byte-pair per frame interval and pushes it to
    the appsrc, which ``do-timestamp``s it onto the pipeline running clock so
    cccombiner aligns it with the picture.  A null pair (0x80,0x80) is sent on
    idle frames to keep the cadence.

    The pacer runs on its own thread — NOT the video streaming thread — because
    pushing into cccombiner's caption pad from within its own upstream (video)
    streaming thread deadlock-guards to GST_FLOW_NOT_LINKED on a live pipeline.
    """

    # Cap the backlog so a flood of text can't grow memory without bound.  At
    # 30 fps the drain rate is 30 pairs/s ≈ 60 chars/s, far above real speech.
    _MAX_QUEUE = 2000

    def __init__(self, config: dict) -> None:
        self._encoder = RollUp608Encoder(
            int((config or {}).get('rollup_rows', 2)))
        self._queue: 'collections.deque' = collections.deque()
        self._lock = threading.Lock()
        self._fps = 30
        self._frame_dur = Gst.SECOND // 30  # refined once fps is known
        self.appsrc: Optional[Gst.Element] = None
        self._pusher: Optional[threading.Thread] = None
        self._running = False
        self._drops = 0
        # Words not yet spoken at the picture's current place in the source:
        # (source time, order, word).
        self._pending: List[Tuple[float, int, str]] = []
        self._seq = itertools.count()
        # Running-times of actual video frames, fed by the egress video probe.
        # The pusher emits exactly one caption pair per frame, stamped with the
        # frame's own timestamp — CEA-608 is a frame-locked stream, so this 1:1
        # lockstep (not a free-running wall clock) is what keeps it in sync.
        self._ticks: '_queue.Queue' = _queue.Queue()

    # ── pipeline wiring ───────────────────────────────────────────────────────
    def build_branch(self, pipeline: Gst.Pipeline, fps,
                     cdp: bool = False) -> Gst.Element:
        """
        Create the appsrc → ccconverter branch, add it to *pipeline*, and return
        the tail element whose src pad links to cccombiner.caption.

        The branch carries cc_data for an encoder, or with *cdp* whole caption
        packets for SDI: decklinkvideosink drops cc_data over 46 bytes, and a
        29.97 fps frame carries 60.
        """
        rate = Fraction(fps)
        self._fps = max(1, round(rate))
        self._frame_dur = int(Gst.SECOND / rate)
        framerate = f'framerate={rate.numerator}/{rate.denominator}'

        appsrc = Gst.ElementFactory.make('appsrc', 'cc-appsrc')
        appsrc.set_property('format', Gst.Format.TIME)
        appsrc.set_property('is-live', True)
        # We stamp each buffer with the exact video-frame running time ourselves
        # (see _run), so the caption track is frame-locked to the picture — NOT
        # do-timestamp, whose wall-clock jitter desyncs the stateful 608 stream.
        appsrc.set_property('do-timestamp', False)
        appsrc.set_property('caps', Gst.Caps.from_string(
            f'closedcaption/x-cea-608,format=raw,{framerate}'))

        conv = Gst.ElementFactory.make('ccconverter', 'cc-conv')
        capsf = Gst.ElementFactory.make('capsfilter', 'cc-caps')
        capsf.set_property('caps', Gst.Caps.from_string(
            f'closedcaption/x-cea-708,format=cdp,{framerate}' if cdp
            else 'closedcaption/x-cea-708,format=cc_data'))

        for el in (appsrc, conv, capsf):
            pipeline.add(el)
        appsrc.link(conv)
        conv.link(capsf)

        self.appsrc = appsrc
        return capsf

    # ── producer side (ASR thread) ────────────────────────────────────────────
    def push_text(self, text: str, start: Optional[float] = None,
                  end: Optional[float] = None) -> None:
        """Append committed ASR text to the roll-up caption stream.

        With *start* and *end* (seconds on the source timeline), each word waits
        for the picture it was spoken over; words already past go out at once.
        """
        words = (text or '').split()
        if not words:
            return
        with self._lock:
            if start is None:
                self._enqueue(text)
                return
            step = max(0.0, (end or start) - start) / len(words)
            for i, word in enumerate(words):
                bisect.insort(self._pending,
                              (start + i * step, next(self._seq), word))

    def _release_due(self, source_time: Optional[float]) -> None:
        while self._pending and (source_time is None
                                 or self._pending[0][0] <= source_time):
            self._enqueue(self._pending.pop(0)[2])

    def _enqueue(self, text: str) -> None:
        """Encode *text* onto the byte-pair queue. Caller holds the lock."""
        pairs = self._encoder.add(text)
        if len(self._queue) + len(pairs) > self._MAX_QUEUE:
            # Flood: the pacer (≤ one pair/frame) can't keep up. Dropping
            # mid-sequence would desync the stateful 608 stream forever, so
            # instead clear, erase the screen, and let the encoder re-init
            # cleanly on the next push.
            self._queue.clear()
            self._queue.extend([EDM, EDM])
            self._encoder.reset()
            self._drops += 1
            print(f'[Caption] queue flood — reset (#{self._drops})')
            return
        self._queue.extend(pairs)

    def push_lines(self, lines) -> None:
        """Compat shim: join display rows and append as text."""
        if not lines:
            return
        self.push_text(' '.join(str(l) for l in lines if l))

    # ── frame-locked pusher (own thread) ───────────────────────────────────────
    def start(self) -> None:
        """Start the pusher thread. It emits one caption pair per video frame as
        frames arrive (via on_video_frame), so the caption track stays locked to
        the picture. Runs on its own thread — pushing into cccombiner from the
        video streaming thread deadlock-guards to NOT_LINKED on a live pipeline."""
        if self._running:
            return
        self._running = True
        self._pusher = threading.Thread(target=self._run, daemon=True,
                                        name='cc-pusher')
        self._pusher.start()

    def on_video_frame(self, running_time: int,
                       source_time: Optional[float] = None) -> None:
        """Called from the egress video pad probe, once per output frame.
        *source_time* is the frame's own place in the source, in seconds."""
        if self._running:
            self._ticks.put((running_time, source_time))

    def _run(self) -> None:
        while self._running:
            try:
                tick = self._ticks.get(timeout=0.3)
            except _queue.Empty:
                continue
            self.emit_for_frame(*tick)

    def emit_for_frame(self, pts=None,
                       source_time: Optional[float] = None) -> None:
        """Push exactly one 608 byte-pair (or a null pair) stamped with the
        given video-frame running time."""
        if self.appsrc is None:
            return
        with self._lock:
            self._release_due(source_time)
            pair = self._queue.popleft() if self._queue else FRAME_NULL
        buf = Gst.Buffer.new_allocate(None, 2, None)
        buf.fill(0, bytes(pair))
        if pts is not None and pts != Gst.CLOCK_TIME_NONE:
            buf.pts = pts
        buf.duration = self._frame_dur
        self.appsrc.emit('push-buffer', buf)

    def stop(self) -> None:
        self._running = False
        if self._pusher and self._pusher is not threading.current_thread():
            self._pusher.join(timeout=1.0)
        if self.appsrc is not None:
            self.appsrc.emit('end-of-stream')

    # backward-compat alias
    def close(self) -> None:
        self.stop()


# ══════════════════════════════════════════════════════════════════════════════
# Egress pipeline (M3)
# ══════════════════════════════════════════════════════════════════════════════
class EgressPipeline:
    """
    Decode an A/V source, re-encode with embedded closed captions, and mux back
    out to an RTMP endpoint (or a local file for validation).

    *dest* picks the container and sink: ``rtmp(s)://`` → FLV, ``srt://`` and
    ``udp://`` → MPEG-TS, anything else → a local file (``.ts`` is MPEG-TS,
    otherwise FLV).

    *source_uri* may be ``sdi://N`` to capture a DeckLink sub-device directly,
    and *dest* may be ``sdi://N`` to play out of one. SDI output carries closed
    captions only.

    With *burnin* set, captions are drawn into the picture (open captions)
    instead of embedded. Either way A/V is held back ``caption_delay_ms`` so
    each word appears as it is spoken.
    """

    def __init__(self, source_uri: str, dest: str, config: dict,
                 injector: Optional[CaptionInjector] = None,
                 burnin: Optional[BurnInCaptions] = None) -> None:
        Gst.init(None)
        if burnin is not None and injector is not None:
            raise ValueError('captions are either burnt in or embedded, not both')
        self._source_uri = source_uri
        self._dest = dest
        self._cfg = config or {}
        # "30" or "30000/1001". Embedded captions need a whole-number rate.
        self._rate = Fraction(str(self._cfg.get('fps', 30)))
        self._fps = round(self._rate)
        if injector is not None:
            self._rate = Fraction(self._fps)
        self._sdi_out = sdi_index(dest)
        if self._sdi_out is not None:
            if burnin is not None:
                raise ValueError('SDI output carries closed captions only')
            self._rate = _SDI_RATE
            self._fps = round(_SDI_RATE)
        self._delay_ms = int(self._cfg.get('caption_delay_ms', 0))
        # Input spec limits — streams above this are rejected (CPU re-encode is
        # only real-time-safe up to ~1080p60).
        self._max_w = int(self._cfg.get('max_width', 1920))
        self._max_h = int(self._cfg.get('max_height', 1080))
        self._max_fps = int(self._cfg.get('max_fps', 60))
        self.injector = injector
        self.burnin = burnin
        self._overlay_text = ''
        self._font_family = self._cfg.get('font', 'DejaVu Sans Bold')
        box = self._cfg.get('box', '10,75,80,17')
        self._style = self._fit_style(
            int(self._cfg.get('size', 18)), *(float(v) for v in str(box).split(',')))
        self._frame_size = (0, 0)
        self._last_frame: Optional[Gst.Sample] = None
        self._preview_lock = threading.Lock()
        self._preview = (None, b'')   # (frame it was made from, JPEG)
        self._delay_lock = threading.Lock()
        self._delay_armed = False
        self._delay_offset = 0   # ns added to source times by the hold-back

        self._pipeline: Optional[Gst.Pipeline] = None
        self._loop: Optional[GLib.MainLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._ended = False
        self._end_cb = None
        self._audio_cb = None
        self._start_time = 0.0
        self._vsegment: Optional[Gst.Segment] = None

    # Adapter-compatible interface (mirrors io/base.InputOutputManager) so an
    # EgressPipeline can drive the ASR pipeline exactly like an input adapter.
    def set_audio_callback(self, cb) -> None:
        """Receive 16 kHz mono F32 AudioChunks for ASR (tapped off the source)."""
        self._audio_cb = cb

    def set_end_callback(self, cb) -> None:
        self._end_cb = cb

    @property
    def sample_rate(self) -> int:
        return _ASR_SAMPLE_RATE

    @property
    def start_epoch(self) -> float:
        return self._start_time

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        self._pipeline = self._build()
        bus = self._pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect('message::error', self._on_error)
        bus.connect('message::eos', self._on_eos)

        self._loop = GLib.MainLoop()
        self._running = True
        self._start_time = time.time()
        started = self._pipeline.set_state(Gst.State.PLAYING)
        if (self._sdi_out is not None
                and started == Gst.StateChangeReturn.FAILURE):
            self._running = False
            self._pipeline.set_state(Gst.State.NULL)
            raise RuntimeError(
                f'could not open SDI output {self._sdi_out} (is the card '
                'installed, and the connector free and set as an output?)')
        self._thread = threading.Thread(
            target=self._loop.run, daemon=True, name='egress-loop')
        self._thread.start()
        if self.injector is not None:
            self.injector.start()   # begin pacing captions onto the clock
        if self._is_sdi:
            threading.Thread(target=self._sdi_signal_check, daemon=True,
                             name='egress-sdi-signal').start()

    def stop(self) -> None:
        self._running = False
        if self.injector:
            self.injector.stop()
        if self._pipeline:
            self._pipeline.send_event(Gst.Event.new_eos())
            # give the muxer a moment to finalise the file/stream
            for _ in range(20):
                if self._ended:
                    break
                time.sleep(0.05)
            self._pipeline.set_state(Gst.State.NULL)
        if self._loop and self._loop.is_running():
            self._loop.quit()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)

    @property
    def is_running(self) -> bool:
        return self._running

    # ── construction ──────────────────────────────────────────────────────────
    def _build(self) -> Gst.Pipeline:
        p = Gst.Pipeline.new('egress')
        burn = self.burnin is not None

        if self._is_sdi:
            return self._finish_build(p, None, burn)
        src = Gst.ElementFactory.make('uridecodebin', 'src')
        src.set_property('uri', self._source_uri)
        # Force software decoders so frames land in system memory.  Hardware
        # (NVDEC) decode yields video/x-raw(memory:CUDAMemory) which the CPU
        # caption/encode chain can't negotiate, and keeps one consistent path.
        try:
            src.set_property('force-sw-decoders', True)
        except Exception:
            pass
        return self._finish_build(p, src, burn)

    def _finish_build(self, p: Gst.Pipeline, src: Optional[Gst.Element],
                      burn: bool) -> Gst.Pipeline:
        hold = burn or self._delay_ms > 0
        # ── video chain: queue → normalize → cccombiner → x264 → parse → mux ──
        # Plain decoupling queue — do NOT use min-threshold-time to delay: on a
        # live stream it gates output whenever the buffer dips below the
        # threshold, producing chunky/stuttering A/V. _link_hold does it.
        vqueue = self._mk('queue', 'vqueue', max_size_buffers=0,
                          max_size_bytes=0, max_size_time=2 * Gst.SECOND)
        # Normalize arbitrary decoded video (any pixel format / framerate the
        # encoder sends) to a fixed format + framerate.  Without this, a real
        # feed at e.g. 29.97/60 fps or NV12 fails caps negotiation into
        # cccombiner/x264enc (the caption pad is locked to fps/1) and the whole
        # pipeline errors with not-negotiated (-4).
        vconv = Gst.ElementFactory.make('videoconvert', 'vconv')
        vrate = Gst.ElementFactory.make('videorate', 'vrate')
        vscale = Gst.ElementFactory.make('videoscale', 'vscale')
        vcaps = Gst.ElementFactory.make('capsfilter', 'vcaps')
        vcaps.set_property('caps', Gst.Caps.from_string(self._video_caps()))
        cccombiner = Gst.ElementFactory.make('cccombiner', 'cc')
        # Give the aggregator slack so a caption pair pushed just after its video
        # frame passes the probe still lands on that frame.
        try:
            cccombiner.set_property('latency', 300 * Gst.MSECOND)
        except Exception:
            pass
        to_sdi = self._sdi_out is not None
        # speed-preset MUST be fast enough to encode in real time or the live
        # source backs up and the RTMP server drops us ("reader too slow").
        # veryfast (OBS's own default) is a good quality/speed balance and is
        # easily real-time at 1080p on this 24-thread CPU; bitrate should match
        # the incoming stream so we don't throw away quality on re-encode.
        if to_sdi:
            video_out = [Gst.ElementFactory.make('videoconvert', 'vout')]
        else:
            video_out = [
                self._mk('x264enc', 'venc', tune='zerolatency',
                         speed_preset=self._cfg.get('x264_speed_preset', 'veryfast'),
                         key_int_max=self._fps * 2,
                         bitrate=int(self._cfg.get('bitrate', 6000))),
                Gst.ElementFactory.make('h264parse', 'vparse')]

        # ── audio: tee → [egress: AAC, delayed] + [ASR tap: 16k mono F32] ─────
        atee = Gst.ElementFactory.make('tee', 'atee')
        # egress audio branch (delayed to match the held-back video)
        aqueue = self._mk('queue', 'aqueue', max_size_buffers=0,
                          max_size_bytes=0,
                          max_size_time=self._q_time() if hold
                          else 2 * Gst.SECOND)
        aconv = Gst.ElementFactory.make('audioconvert', 'aconv')
        ares = Gst.ElementFactory.make('audioresample', 'ares')
        acaps = Gst.ElementFactory.make('capsfilter', 'acaps')
        # Keep the source rate (48 kHz) — don't resample to 44.1 kHz (lossy and
        # pointless; YouTube ingests 48 kHz).
        acaps.set_property('caps', Gst.Caps.from_string(
            'audio/x-raw,rate=48000,channels=2'
            + (',format=S16LE,layout=interleaved' if to_sdi else '')))
        audio_out = [] if to_sdi else [
            self._mk('voaacenc', 'aenc',
                     bitrate=int(self._cfg.get('audio_bitrate', 192000))),
            Gst.ElementFactory.make('aacparse', 'aparse')]
        # ASR branch (NOT delayed — ASR must see audio as early as possible so
        # captions are ready by the time the delayed picture catches up)
        asr_q = self._mk('queue', 'asr-q', leaky=2)   # leaky=downstream
        asr_conv = Gst.ElementFactory.make('audioconvert', 'asr-conv')
        asr_res = Gst.ElementFactory.make('audioresample', 'asr-res')
        asr_caps = Gst.ElementFactory.make('capsfilter', 'asr-caps')
        asr_caps.set_property('caps', Gst.Caps.from_string(
            f'audio/x-raw,format=F32LE,channels=1,rate={_ASR_SAMPLE_RATE}'))
        asr_sink = Gst.ElementFactory.make('appsink', 'asr-sink')
        asr_sink.set_property('emit-signals', True)
        asr_sink.set_property('max-buffers', 20)
        asr_sink.set_property('drop', True)
        asr_sink.set_property('sync', False)

        # ── muxer + sink, or the card's own picture and sound outputs ─────────
        if to_sdi:
            sinks = self._make_sdi_sinks()
            video_out.append(sinks[0])
            audio_out.append(sinks[1])
        else:
            mux = self._make_mux()
            sink = self._make_sink()
            p.add(mux)
            p.add(sink)
            mux.link(sink)

        for el in (vqueue, vconv, vrate, vscale, vcaps,
                   cccombiner, *video_out,
                   atee, aqueue, aconv, ares, acaps, *audio_out,
                   asr_q, asr_conv, asr_res, asr_caps, asr_sink):
            p.add(el)
        if src is not None:
            p.add(src)

        # static links (everything except the dynamic uridecodebin pads)
        vqueue.link(vconv)
        if burn or self._is_sdi:
            # SDI is usually interlaced, and re-encoding fields would comb.
            # Interlaced output needs both fields' motion, so keep them all.
            deint = self._mk('deinterlace', 'deint',
                             fields=0 if to_sdi else 1)   # 0 = all, 1 = top
            p.add(deint)
            vconv.link(deint)
            deint.link(vrate)
        else:
            vconv.link(vrate)
        vrate.link(vscale)
        vscale.link(vcaps)
        frames = self._link_interlace(p, vcaps) if to_sdi else vcaps
        frames = self._link_hold(p, frames) if hold else frames
        if burn:
            self._link_burnin(p, frames, cccombiner)
        else:
            frames.link(cccombiner)
        self._link_all(cccombiner, *video_out)
        if not to_sdi:
            video_out[-1].link(mux)
        # audio egress branch
        atee.link(aqueue)
        aqueue.link(aconv)
        aconv.link(ares)
        ares.link(acaps)
        if hold:
            adelay = self._mk('clocksync', 'adelay')
            p.add(adelay)
            self._link_all(acaps, adelay, *audio_out)
        else:
            self._link_all(acaps, *audio_out)
        if not to_sdi:
            audio_out[-1].link(mux)
        # audio ASR-tap branch
        atee.link(asr_q)
        asr_q.link(asr_conv)
        asr_conv.link(asr_res)
        asr_res.link(asr_caps)
        asr_caps.link(asr_sink)
        asr_sink.connect('new-sample', self._on_asr_sample)

        # caption branch — the injector's pusher emits one pair per video frame,
        # driven by a probe on the (post-videorate, held-back) video just before
        # cccombiner so captions stay frame-locked to the picture.
        if self.injector is not None:
            tail = self.injector.build_branch(p, self._rate, cdp=to_sdi)
            tail.get_static_pad('src').link(
                cccombiner.get_request_pad('caption'))
            if not hold:
                frames.get_static_pad('src').add_probe(
                    Gst.PadProbeType.EVENT_DOWNSTREAM, self._on_source_segment)
            frames.get_static_pad('src').add_probe(
                Gst.PadProbeType.BUFFER, self._on_video_frame)

        if hold:
            for name in ('vqueue', 'atee'):
                p.get_by_name(name).get_static_pad('sink').add_probe(
                    Gst.PadProbeType.BUFFER | Gst.PadProbeType.EVENT_DOWNSTREAM,
                    self._arm_delay, {})
        if src is not None:
            src.connect('pad-added', self._on_pad_added)
        else:
            self._add_sdi_source(p, vqueue, atee)
        return p

    # ── SDI output ────────────────────────────────────────────────────────────
    def _link_interlace(self, p: Gst.Pipeline, head: Gst.Element) -> Gst.Element:
        """head → interlace → caps: 59.94 frames a second become the two fields
        of 29.97, so motion stays as smooth as the source."""
        inter = self._mk('interlace', 'inter', field_pattern='1:1',
                         top_field_first=True)
        caps = self._mk('capsfilter', 'icaps')
        caps.set_property('caps', Gst.Caps.from_string(
            'video/x-raw,interlace-mode=interleaved,framerate='
            f'{self._rate.numerator}/{self._rate.denominator}'))
        p.add(inter)
        p.add(caps)
        self._link_all(head, inter, caps)
        return caps

    def _make_sdi_sinks(self) -> Tuple[Gst.Element, Gst.Element]:
        """The card's picture and sound outputs."""
        video = self._mk('decklinkvideosink', 'sdi-video-out',
                         device_number=self._sdi_out, mode=_SDI_MODE,
                         cc_line=_SDI_CC_LINE)
        audio = self._mk('decklinkaudiosink', 'sdi-audio-out',
                         device_number=self._sdi_out)
        for sink in (video, audio):
            # As in _make_sink: the hold-back would stop these prerolling.
            sink.set_property('async', False)
        return video, audio

    # ── hold-back ─────────────────────────────────────────────────────────────
    def _link_hold(self, p: Gst.Pipeline, head: Gst.Element) -> Gst.Element:
        """head → delay queue → clocksync. Returns the clocksync."""
        hold = self._mk('queue', 'vhold', max_size_buffers=0,
                        max_size_bytes=0, max_size_time=self._q_time())
        vdelay = self._mk('clocksync', 'vdelay')
        p.add(hold)
        p.add(vdelay)
        head.link(hold)
        hold.link(vdelay)
        # The source's own timeline, before the hold-back re-stamps it.
        vdelay.get_static_pad('sink').add_probe(
            Gst.PadProbeType.EVENT_DOWNSTREAM, self._on_source_segment)
        return vdelay

    # ── burnt-in captions ─────────────────────────────────────────────────────
    def _link_burnin(self, p: Gst.Pipeline, head: Gst.Element,
                     tail: Gst.Element) -> None:
        """head → textoverlay → tail."""
        overlay = self._mk(
            'textoverlay', 'burnin',
            halignment='left', valignment='bottom', line_alignment='left',
            wrap_mode='none', shaded_background=True, shading_value=170,
            draw_shadow=False)
        p.add(overlay)
        self._apply_style(overlay)
        head.link(overlay)
        overlay.link(tail)
        # Runs on the video streaming thread, so text changes on exact frames.
        head.get_static_pad('src').add_probe(
            Gst.PadProbeType.BUFFER | Gst.PadProbeType.EVENT_DOWNSTREAM,
            self._on_burnin_frame, overlay)
        overlay.get_static_pad('src').add_probe(
            Gst.PadProbeType.BUFFER, self._keep_frame)

    # Text metrics for DejaVu Sans Bold, as a share of picture width per point
    # of size. The character width is for a wide line, so rows rarely overrun.
    _CHAR_W, _ROW_H = 0.0014, 0.0025
    _MIN_CHARS = 12
    _SIZES = (10, 32)

    @classmethod
    def _fit_style(cls, size: int, x: float, y: float, w: float,
                   h: float) -> dict:
        """A size and box (in % of the picture) that hold at least one readable
        row and lie inside the picture."""
        size = max(cls._SIZES[0], min(cls._SIZES[1], size))
        # Row height is a share of width; 16:9 turns it into a share of height.
        w = min(100.0, max(w, 100 * cls._CHAR_W * size * cls._MIN_CHARS))
        h = min(100.0, max(h, 100 * cls._ROW_H * size * 16 / 9))
        x = max(0.0, min(100 - w, x))
        y = max(0.0, min(100 - h, y))
        return {'size': size, 'x': round(x, 2), 'y': round(y, 2),
                'w': round(w, 2), 'h': round(h, 2)}

    @property
    def caption_style(self) -> dict:
        return dict(self._style)

    def set_caption_style(self, **change) -> dict:
        """Change size, x, y, w or h of burnt-in captions while the feed runs.
        The box is adjusted if it can't hold a row. Returns the style in effect."""
        style = {**self._style, **change}
        if not all(math.isfinite(v) for v in style.values()):
            raise ValueError('caption box and size must be numbers')
        style['size'] = int(style['size'])
        self._style = self._fit_style(**style)
        overlay = (self._pipeline.get_by_name('burnin')
                   if self._pipeline else None)
        if overlay is not None:
            self._apply_style(overlay)
        return self.caption_style

    def _apply_style(self, overlay: Gst.Element) -> None:
        st = self._style
        width, height = self._frame_size
        rows = 1
        if width:
            row_h = self._ROW_H * st['size'] * width
            rows = max(1, int(height * st['h'] / 100 / row_h + 0.01))
        chars = int(st['w'] / 100 / (self._CHAR_W * st['size']) + 0.01)
        overlay.set_property('font-desc', f"{self._font_family} {st['size']}")
        overlay.set_property('xpad', int(width * st['x'] / 100))
        # Rows roll up from the bottom of the box.
        overlay.set_property(
            'ypad', int(height * (100 - st['y'] - st['h']) / 100))
        self.burnin.set_layout(rows, chars)

    # ── dashboard preview ─────────────────────────────────────────────────────
    def _keep_frame(self, pad, info) -> Gst.PadProbeReturn:
        # Only a reference is kept. The JPEG is made in the caller's thread, so
        # a preview can never hold up the feed.
        self._last_frame = Gst.Sample.new(
            info.get_buffer(), pad.get_current_caps(), None, None)
        return Gst.PadProbeReturn.OK

    def preview_jpeg(self) -> Optional[bytes]:
        """The picture going out now, captions included. None before the first
        frame."""
        with self._preview_lock:
            frame = self._last_frame
            if frame is not None and frame is not self._preview[0]:
                try:
                    out = GstVideo.video_convert_sample(
                        frame, Gst.Caps.from_string(
                            'image/jpeg,width=640,height=360'), 2 * Gst.SECOND)
                except GLib.Error as exc:
                    print(f'[Preview] {exc}')
                    return None
                buf = out.get_buffer()
                self._preview = (frame, buf.extract_dup(0, buf.get_size()))
            return self._preview[1] or None

    @property
    def captions_on_screen(self) -> bool:
        return bool(self._overlay_text)

    def _arm_delay(self, _pad, info, seg: dict) -> Gst.PadProbeReturn:
        """On the first buffer of either stream, fix the hold-back for both.

        The source's running time can trail the clock (slow connect), so that
        gap is added; otherwise it would eat into the caption delay."""
        if info.type & Gst.PadProbeType.EVENT_DOWNSTREAM:
            ev = info.get_event()
            if ev is not None and ev.type == Gst.EventType.SEGMENT:
                seg['segment'] = ev.parse_segment()
            return Gst.PadProbeReturn.OK
        with self._delay_lock:
            if not self._delay_armed:
                buf = info.get_buffer()
                clock = self._pipeline.get_clock() if self._pipeline else None
                if clock is None or 'segment' not in seg:
                    return Gst.PadProbeReturn.OK
                now = clock.get_time() - self._pipeline.get_base_time()
                rt = seg['segment'].to_running_time(Gst.Format.TIME, buf.pts)
                offset = self._delay_ns() + now - rt
                for name in ('vdelay', 'adelay'):
                    el = self._pipeline.get_by_name(name)
                    el.set_property('ts-offset', offset)
                    # Re-stamp too, so the muxer and sink see on-time buffers.
                    el.get_static_pad('src').set_offset(offset)
                self._delay_offset = offset
                self._delay_armed = True
        return Gst.PadProbeReturn.REMOVE

    def _on_source_segment(self, _pad, info) -> Gst.PadProbeReturn:
        ev = info.get_event()
        if ev is not None and ev.type == Gst.EventType.SEGMENT:
            self._vsegment = ev.parse_segment()
        return Gst.PadProbeReturn.OK

    def _on_burnin_frame(self, _pad, info, overlay) -> Gst.PadProbeReturn:
        if info.type & Gst.PadProbeType.EVENT_DOWNSTREAM:
            ev = info.get_event()
            if ev is not None and ev.type == Gst.EventType.CAPS:
                st = ev.parse_caps().get_structure(0)
                self._frame_size = (st.get_int('width')[1],
                                    st.get_int('height')[1])
                self._apply_style(overlay)
            return Gst.PadProbeReturn.OK
        # Words carry the source's own timestamps (see _on_asr_sample), so they
        # match the picture however unevenly the source was delivered.
        pts = info.get_buffer().pts
        if self._vsegment is None or pts == Gst.CLOCK_TIME_NONE:
            return Gst.PadProbeReturn.OK
        rt = self._vsegment.to_running_time(Gst.Format.TIME, pts)
        if rt == Gst.CLOCK_TIME_NONE:
            return Gst.PadProbeReturn.OK
        text = self.burnin.text_at(rt / Gst.SECOND)
        if text != self._overlay_text:
            self._overlay_text = text
            # textoverlay parses Pango markup, so & and < must be escaped.
            overlay.set_property('text', GLib.markup_escape_text(text))
        return Gst.PadProbeReturn.OK

    # ── SDI source ────────────────────────────────────────────────────────────
    @property
    def _is_sdi(self) -> bool:
        return self._source_uri.lower().startswith('sdi://')

    def _add_sdi_source(self, p, vqueue, atee) -> None:
        index = int(self._source_uri[len('sdi://'):])
        vsrc = self._mk('decklinkvideosrc', 'sdi-video', device_number=index)
        asrc = self._mk('decklinkaudiosrc', 'sdi-audio', device_number=index,
                        connection='embedded')
        for el in (vsrc, asrc):
            p.add(el)
        vsrc.link(vqueue)
        asrc.link(atee)

    def _sdi_signal_check(self) -> None:
        """Fail at startup if the input never locks. A later signal loss keeps
        the output up: dropping the feed is worse on air than a black picture."""
        vsrc = self._pipeline.get_by_name('sdi-video')
        deadline = time.time() + float(
            self._cfg.get('signal_timeout_ms', 6000)) / 1000.0
        while self._running and time.time() < deadline:
            if vsrc.get_property('signal'):
                print(f'[Egress] SDI signal locked on {self._source_uri}')
                return
            time.sleep(0.25)
        if self._running:
            self._fail(f'No SDI signal on input {self._source_uri[6:]}. Check '
                       'the cable and which connector it is in.')

    def _on_pad_added(self, _src, pad: Gst.Pad) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        name = caps.to_string() if caps else ''
        if name.startswith('video/'):
            if not self._check_video_spec(caps):
                return
            sink = self._pipeline.get_by_name('vqueue').get_static_pad('sink')
            if not sink.is_linked():
                pad.link(sink)
        elif name.startswith('audio/'):
            sink = self._pipeline.get_by_name('atee').get_static_pad('sink')
            if not sink.is_linked():
                pad.link(sink)
        else:
            fake = Gst.ElementFactory.make('fakesink', None)
            fake.set_property('sync', False)
            self._pipeline.add(fake)
            fake.sync_state_with_parent()
            pad.link(fake.get_static_pad('sink'))

    def _check_video_spec(self, caps: Gst.Caps) -> bool:
        """Reject inputs above the supported limit (default 1920x1080@60).
        Returns True if within spec, else fails the session and returns False."""
        st = caps.get_structure(0)
        ok_w, w = st.get_int('width')
        ok_h, h = st.get_int('height')
        ok_fr, fr_n, fr_d = st.get_fraction('framerate')
        fps = (fr_n / fr_d) if (ok_fr and fr_d) else 0
        if (ok_w and w > self._max_w) or (ok_h and h > self._max_h) \
                or (fps > self._max_fps + 0.5):
            self._fail(
                f'Input is {w}x{h}'
                + (f'@{round(fps)}fps' if fps else '')
                + f' — exceeds the {self._max_w}x{self._max_h}@{self._max_fps} '
                'limit. Lower your encoder/OBS output resolution or framerate.')
            return False
        return True

    def _fail(self, message: str) -> None:
        """Reject the stream with a user-facing message and tear down."""
        if self._ended:
            return
        print(f'[Egress] rejected: {message}')
        self._notify_end(message)
        # tear down off the streaming thread (pad-added) to avoid a deadlock
        GLib.idle_add(self._safe_null)

    def _safe_null(self) -> bool:
        self._running = False
        if self._pipeline:
            self._pipeline.set_state(Gst.State.NULL)
        if self._loop and self._loop.is_running():
            self._loop.quit()
        return False

    def _on_video_frame(self, _pad, info) -> Gst.PadProbeReturn:
        # Buffers still carry source times here, so running time downstream is
        # that plus the hold-back.
        pts = info.get_buffer().pts
        rt = pts
        if self._vsegment is not None and pts != Gst.CLOCK_TIME_NONE:
            rt = self._vsegment.to_running_time(Gst.Format.TIME, pts)
        if rt == Gst.CLOCK_TIME_NONE:
            self.injector.on_video_frame(rt)
        else:
            self.injector.on_video_frame(rt + self._delay_offset,
                                         rt / Gst.SECOND)
        return Gst.PadProbeReturn.OK

    def _on_asr_sample(self, appsink) -> Gst.FlowReturn:
        sample = appsink.emit('pull-sample')
        if sample is None or self._audio_cb is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        ok, mi = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.ERROR
        try:
            samples = np.frombuffer(mi.data, dtype=np.float32).copy()
            # Chunk end on the source timeline; ASR counts back from it.
            rt = sample.get_segment().to_running_time(Gst.Format.TIME, buf.pts)
            if rt == Gst.CLOCK_TIME_NONE:
                return Gst.FlowReturn.OK
            ts = rt / Gst.SECOND + len(samples) / _ASR_SAMPLE_RATE
            self._audio_cb(AudioChunk(samples=samples, timestamp=ts,
                                      sample_rate=_ASR_SAMPLE_RATE))
        finally:
            buf.unmap(mi)
        return Gst.FlowReturn.OK

    # ── helpers ───────────────────────────────────────────────────────────────
    def _video_caps(self) -> str:
        """The fixed picture format every source is brought to."""
        if self._sdi_out is not None:
            fields = self._rate * 2
            return ('video/x-raw,format=UYVY,width=1920,height=1080,'
                    'pixel-aspect-ratio=1/1,colorimetry=bt709,'
                    f'framerate={fields.numerator}/{fields.denominator}')
        return ('video/x-raw,format=I420,'
                f'framerate={self._rate.numerator}/{self._rate.denominator}'
                + self._size_caps())

    def _size_caps(self) -> str:
        w, h = self._cfg.get('width'), self._cfg.get('height')
        return (f',width={int(w)},height={int(h)},pixel-aspect-ratio=1/1'
                if w and h else '')

    def _make_mux(self) -> Gst.Element:
        dest = self._dest.lower()
        if dest.startswith(('srt://', 'udp://')) or dest.endswith('.ts'):
            # 7 TS packets per buffer = one 1316-byte network datagram.
            return self._mk('mpegtsmux', 'mux', alignment=7)
        return self._mk('flvmux', 'mux', streamable=True)

    def _make_sink(self) -> Gst.Element:
        dest = self._dest.lower()
        if dest.startswith('rtmp'):
            sink = self._mk('rtmp2sink', 'sink', location=self._dest)
        elif dest.startswith('srt://'):
            sink = self._mk('srtsink', 'sink', uri=self._dest)
            if 'latency=' not in dest:
                sink.set_property('latency',
                                  int(self._cfg.get('srt_latency_ms', 500)))
        elif dest.startswith('udp://'):
            url = urllib.parse.urlparse(self._dest)
            sink = self._mk('udpsink', 'sink', host=url.hostname, port=url.port)
        else:
            sink = self._mk('filesink', 'sink', location=self._dest)
        if self.burnin is not None or self._delay_ms > 0:
            # Nothing reaches the sink until the hold-back has elapsed, so
            # waiting for it to preroll would keep the pipeline out of PLAYING.
            sink.set_property('async', False)
        return sink

    def _delay_ns(self) -> int:
        return self._delay_ms * Gst.MSECOND

    def _q_time(self) -> int:
        # headroom above the delay so the queue never blocks steady state
        return self._delay_ns() + 2 * Gst.SECOND

    @staticmethod
    def _link_all(*elements: Gst.Element) -> None:
        for a, b in zip(elements, elements[1:]):
            a.link(b)

    @staticmethod
    def _mk(factory: str, name: str, **props) -> Gst.Element:
        el = Gst.ElementFactory.make(factory, name)
        for k, v in props.items():
            k = k.replace('_', '-')
            if isinstance(v, str):
                Gst.util_set_object_arg(el, k, v)   # enums by nick
            else:
                el.set_property(k, v)
        return el

    # ── bus handlers ──────────────────────────────────────────────────────────
    def _notify_end(self, reason: str) -> None:
        if self._ended:
            return
        self._ended = True
        if self._end_cb:
            threading.Thread(target=self._end_cb, args=(reason,),
                             daemon=True).start()

    def _on_error(self, _bus, msg) -> None:
        err, dbg = msg.parse_error()
        print(f'[Egress] ERROR: {err.message}  ({dbg})')
        self._notify_end(f'{msg.src.get_name()}: {err.message}')

    def _on_eos(self, _bus, _msg) -> None:
        print('[Egress] EOS')
        self._notify_end('eos')
