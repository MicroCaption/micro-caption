"""Command line for the town lexicon tools. See README.md in this folder."""

import argparse
import os
import re
import sys

import yaml

_SERVER = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SERVER)

from tools.lexicon.ai import DEFAULT_MODEL  # noqa: E402

_GPU_GIB = 3.5   # enough for Parakeet; leaves room for a live MicroCap beside it
_STATES = {'massachusetts': 'ma', 'new hampshire': 'nh'}


def _limit_gpu() -> None:
    import torch
    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(1.0, _GPU_GIB * 2**30 / total))


def main() -> None:
    parser = argparse.ArgumentParser(prog='tools/lexicon.sh', description=__doc__)
    parser.add_argument('step', choices=['make', 'build', 'speak', 'hear', 'measure'],
                        help='make = build, then hear; speak = only the voice clips for hear')
    parser.add_argument('town', help='official spelling, e.g. Chelmsford')
    parser.add_argument('state', help='full name, e.g. Massachusetts')
    parser.add_argument('--recording', help='measure: audio or video file of a meeting')
    parser.add_argument('--strength', type=float, help='measure: try another strength')
    parser.add_argument('--no-cuda-graphs', action='store_true',
                        help="use the plain GPU decoding loop")
    parser.add_argument('--model', default=DEFAULT_MODEL)
    args = parser.parse_args()

    slug = re.sub(r'[^a-z0-9]+', '-', args.town.lower()).strip('-')
    state = args.state.lower()
    slug += '-' + _STATES.get(state, re.sub(r'[^a-z]+', '-', state))
    lexicon = os.path.join(_SERVER, 'config', 'lexicons', f'{slug}.json')
    cache = os.path.join(_SERVER, 'logs', 'lexicon', slug)
    os.makedirs(cache, exist_ok=True)
    with open(os.path.join(_SERVER, 'config', 'settings.yaml')) as f:
        asr = yaml.safe_load(f)['asr']
    if args.no_cuda_graphs:
        asr['parakeet']['cuda_graphs'] = False

    if args.step in ('make', 'build'):
        from tools.lexicon.build import build
        build(args.town, args.state, lexicon, cache, args.model)
    if args.step == 'speak':
        from tools.lexicon.hear import speak
        speak(lexicon, cache)
    if args.step in ('make', 'hear'):
        from tools.lexicon.hear import hear
        _limit_gpu()
        hear(lexicon, cache, asr['parakeet'])
    if args.step == 'measure':
        if not args.recording:
            parser.error('measure needs --recording')
        from tools.lexicon.measure import measure
        _limit_gpu()
        # Recordings are often all called audio.wav, so keep the folder's name too.
        path = os.path.abspath(args.recording)
        name = os.path.basename(os.path.dirname(path)) + '-' + os.path.splitext(
            os.path.basename(path))[0]
        if args.strength is not None:
            name += f'-{args.strength}'
        out = os.path.join(cache, f'measure-{name}.json')
        measure(path, lexicon, out, asr, args.model, args.strength)
        print(f'Details: {out}')


if __name__ == '__main__':
    main()
