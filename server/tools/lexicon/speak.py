"""
Reads JSON lines {"text", "voice", "path"} and writes a WAV for each with Piper.

Runs in its own Python (see hear.py) because Piper is not part of MicroCap.
"""

import json
import sys
import wave
from pathlib import Path

import onnxruntime
from piper import PiperVoice, SynthesisConfig
from piper.download_voices import download_voice

MODEL = 'en_US-libritts_r-medium'   # one model, 900 different speakers

folder = Path(sys.argv[1])
if not (folder / f'{MODEL}.onnx').exists():
    download_voice(MODEL, folder)

# Piper would otherwise take every core, which a live feed may need.
_Options = onnxruntime.SessionOptions


def _one_core():
    options = _Options()
    options.intra_op_num_threads = 1
    return options


onnxruntime.SessionOptions = _one_core
voice = PiperVoice.load(folder / f'{MODEL}.onnx')
for line in sys.stdin:
    job = json.loads(line)
    with wave.open(job['path'], 'wb') as wav:
        voice.synthesize_wav(job['text'], wav, SynthesisConfig(speaker_id=job['voice']))
