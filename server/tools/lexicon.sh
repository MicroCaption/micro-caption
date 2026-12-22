#!/usr/bin/env bash
# Town lexicon tools, with the CUDA library path that run.sh uses.
#   ./tools/lexicon.sh make Chelmsford Massachusetts
set -euo pipefail
cd "$(dirname "$0")/.."
export LD_LIBRARY_PATH="$(pwd)/vendor/cudnn/lib:/usr/local/lib/ollama/cuda_v12${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONUNBUFFERED=1
exec ../.venv/bin/python3 -m tools.lexicon "$@"
