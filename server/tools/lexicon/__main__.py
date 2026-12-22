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
    parser.add_argument('step', choices=['build', 'agenda', 'measure'])
    parser.add_argument('town', help='official spelling, e.g. Chelmsford')
    parser.add_argument('state', help='full name, e.g. Massachusetts')
    parser.add_argument('source', nargs='?', help='agenda: its web address or file; measure: a '
                        'recording, or the .cues.json that an earlier measure saved')
    parser.add_argument('--model', default=DEFAULT_MODEL)
    args = parser.parse_args()
    if args.step != 'build' and not args.source:
        parser.error(f'{args.step} needs a source')

    slug = re.sub(r'[^a-z0-9]+', '-', args.town.lower()).strip('-')
    state = args.state.lower()
    slug += '-' + _STATES.get(state, re.sub(r'[^a-z]+', '-', state))
    lexicon = os.path.join(_SERVER, 'config', 'lexicons', f'{slug}.json')
    cache = os.path.join(_SERVER, 'logs', 'lexicon', slug)
    os.makedirs(cache, exist_ok=True)

    if args.step == 'build':
        from tools.lexicon.build import build
        build(args.town, args.state, lexicon, cache, args.model)
    elif args.step == 'agenda':
        from microcaption.asr.names import agenda_path
        from tools.lexicon.build import agenda
        agenda(args.source, args.town, args.state, agenda_path(lexicon), cache, args.model)
    else:
        from tools.lexicon.measure import measure
        with open(os.path.join(_SERVER, 'config', 'settings.yaml')) as f:
            asr = yaml.safe_load(f)['asr']
        # Recordings are often all called audio.wav, so keep the folder's name too.
        path = os.path.abspath(args.source)
        name = '-'.join(path.removesuffix('.cues.json').split(os.sep)[-2:]).rsplit('.', 1)[0]
        if not path.endswith('.json'):
            _limit_gpu()
        out = os.path.join(cache, f'measure-{name}.json')
        measure(path, lexicon, out, asr, args.model)
        print(f'Details: {out}')


if __name__ == '__main__':
    main()
