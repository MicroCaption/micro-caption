#!/usr/bin/env python3
"""
Loopback proof for burnt-in captions: fake OBS → mediamtx → EgressPipeline →
SRT listener, RTMP server, or .ts file. No GPU: captions are pushed directly.

Each second the source flashes white with a beep. The test hears each beep the
way ASR would and captions it, then checks in the received video that caption
and flash appear on the same frame.

Run from server/:  python3 scratch/burnin_loopback_test.py [srt|rtmp] [WxH] [SECONDS]
The received stream is written to /tmp/burnin_<mode>.ts.
"""
import os
import socket
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from microcaption.caption.burnin import BurnInCaptions
from microcaption.io.egress import EgressPipeline

MODE = sys.argv[1] if len(sys.argv) > 1 else 'srt'
SIZE = sys.argv[2] if len(sys.argv) > 2 else '1280x720'
SECONDS = int(sys.argv[3]) if len(sys.argv) > 3 else 20
PORT = {'srt': 19351, 'rtmp': 19352}[MODE]
OUT = f'/tmp/burnin_{MODE}.ts'
SOURCE = f'rtmp://127.0.0.1:{PORT}/live/stream'
DEST, LISTEN = {
    'srt': ('srt://127.0.0.1:19360', 'srt://127.0.0.1:19360?mode=listener'),
    'rtmp': (f'rtmp://127.0.0.1:{PORT}/telvue-rtmp/test',
             f'rtmp://127.0.0.1:{PORT}/telvue-rtmp/test'),
}[MODE]
DELAY_MS = 4000


def check_sync() -> bool:
    """Compare, frame by frame, when the flash and the caption box appear."""
    w, h = 320, 180
    raw = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', OUT, '-vf', f'scale={w}:{h}',
         '-pix_fmt', 'gray', '-f', 'rawvideo', '-'],
        capture_output=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, h, w)
    flash = frames[:, 60:100].mean(axis=(1, 2)) > 200
    # Inside a flash, the caption box is the only dark thing in this area.
    box = frames[:, 152:160, 36:80].mean(axis=(1, 2)) < 170
    starts = np.flatnonzero(flash[1:] & ~flash[:-1]) + 1
    late = [next((k for k in range(4) if i + k < len(box) and flash[i + k]
                  and box[i + k]), None) for i in starts]
    print('flashes:', len(starts), ' caption lag in frames:', late)
    return len(starts) > 5 and all(k is not None and k <= 2 for k in late[1:-1])


def main() -> int:
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env = dict(os.environ, MTX_RTMPADDRESS=f'127.0.0.1:{PORT}')
    procs = []
    with socket.socket() as s:
        server_up = s.connect_ex(('127.0.0.1', PORT)) == 0
    if not server_up:   # any RTMP server already on the port will do
        procs.append(subprocess.Popen(
            [f'{HERE}/../vendor/mediamtx/mediamtx', f'{HERE}/mediamtx.yml'],
            env=env, **quiet))
    burnin = BurnInCaptions({'hold_sec': 0.5})
    eg = EgressPipeline(SOURCE, DEST, {
        'fps': '30000/1001', 'caption_delay_ms': DELAY_MS, 'bitrate': 4000,
    }, burnin=burnin)
    ended, audio, beeps = [], [], []
    eg.set_end_callback(ended.append)

    def on_audio(chunk):
        audio.append(chunk.timestamp)
        loud = np.flatnonzero(np.abs(chunk.samples) > 0.2)
        if len(loud):
            t = chunk.timestamp - (len(chunk.samples) - loud[0]) / 16000
            if not beeps or t - beeps[-1] > 0.5:
                beeps.append(t)
                burnin.push(f'beep{len(beeps)}_Q&A_<live>', t, t)

    eg.set_audio_callback(on_audio)
    try:
        time.sleep(1)
        flash = "drawbox=c=white:t=fill:enable='lt(mod(t,1),0.1)'"
        procs.append(subprocess.Popen(
            ['ffmpeg', '-re', '-f', 'lavfi', '-i',
             f'testsrc2=s={SIZE}:r=30,{flash}', '-re', '-f', 'lavfi', '-i',
             "aevalsrc='0.5*sin(2*PI*1000*t)*lt(mod(t,1),0.1)':s=48000",
             '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency',
             '-g', '30', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-f', 'flv',
             SOURCE], **quiet))
        time.sleep(3)
        recv = ['ffmpeg', '-y', '-i', LISTEN, '-c', 'copy', '-t',
                str(SECONDS), OUT]
        if MODE == 'srt':
            procs.append(subprocess.Popen(recv, **quiet))
            time.sleep(1)
        eg.start()
        if MODE == 'rtmp':
            time.sleep(DELAY_MS / 1000 + 2)   # nothing is published before this
            procs.append(subprocess.Popen(recv, **quiet))
        procs[-1].wait(timeout=SECONDS + 20)
        print('session ended early:', ended or 'no')
        print('ASR audio chunks:', len(audio))
    finally:
        eg.stop()
        for p in procs:
            p.terminate()
    return 0 if check_sync() and not ended else 1


if __name__ == '__main__':
    sys.exit(main())
