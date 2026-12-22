"""
Reads JSON lines {"text", "voice", "path"} and writes a WAV for each with Piper.

Runs in its own Python (see hear.py) because Piper is not part of MicroCap.
"""

import json
import sys
import wave

from piper import PiperVoice, SynthesisConfig
from piper.download_voices import download_voice
from pathlib import Path

MODEL = 'en_US-libritts_r-medium'   # one model, 900 different speakers

folder = Path(sys.argv[1])
if not (folder / f'{MODEL}.onnx').exists():
    download_voice(MODEL, folder)
voice = PiperVoice.load(folder / f'{MODEL}.onnx')
for line in sys.stdin:
    job = json.loads(line)
    with wave.open(job['path'], 'wb') as wav:
        voice.synthesize_wav(job['text'], wav, SynthesisConfig(speaker_id=job['voice']))
