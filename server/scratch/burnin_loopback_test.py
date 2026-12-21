#!/usr/bin/env python3
"""
Loopback proof for burnt-in captions: fake OBS → mediamtx → EgressPipeline →
SRT listener, RTMP server, or .ts file. No GPU: captions are pushed directly.

Each second the source flashes white with a beep, so the received file shows
A/V sync, and captions "N" are timed to second N of the stream.

Run from server/:  python3 scratch/burnin_loopback_test.py [srt|rtmp] [WxH] [SECONDS]
The received stream is written to /tmp/burnin_<mode>.ts.
"""
import os
import socket
import subprocess
import sys
import time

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
    burnin = BurnInCaptions()
    eg = EgressPipeline(SOURCE, DEST, {
        'fps': '30000/1001', 'caption_delay_ms': DELAY_MS, 'bitrate': 4000,
    }, burnin=burnin)
    ended, audio = [], []
    eg.set_end_callback(ended.append)
    eg.set_audio_callback(lambda c: audio.append(c.timestamp))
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
        burnin.push('Q&A <live> captions, burnt in for the TelVue test.', 1, 3)
        for i in range(4, SECONDS + 5):
            burnin.push(f'second {i}.', i, i + 0.5)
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
    return 1 if ended else 0


if __name__ == '__main__':
    sys.exit(main())
