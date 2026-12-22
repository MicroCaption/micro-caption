"""
Asks Claude for structured answers through the `claude` command line tool.

Uses the CLI's own sign-in, so no API key is stored in MicroCap. Web pages are
untrusted text: calls that read them get no tools at all, and only the
source-finding call may use the web.
"""

import hashlib
import json
import os
import subprocess
import tempfile
import time

DEFAULT_MODEL = 'claude-sonnet-5-6'


def ask(prompt: str, schema: dict, *, model: str = DEFAULT_MODEL,
        web: bool = False, timeout: int = 900, cache: str = '') -> dict:
    """With `cache`, a folder, the same question is only ever asked once."""
    saved = ''
    if cache:
        key = json.dumps([prompt, schema, model], sort_keys=True).encode()
        saved = os.path.join(cache, f'ai-{hashlib.sha256(key).hexdigest()[:20]}.json')
        if os.path.exists(saved):
            with open(saved, encoding='utf-8') as f:
                return json.load(f)
    tools = 'WebSearch,WebFetch' if web else ''
    cmd = ['claude', '-p', '--model', model, '--output-format', 'json',
           '--json-schema', json.dumps(schema), '--tools', tools,
           '--setting-sources', '', '--no-session-persistence']
    if web:
        cmd += ['--allowedTools', tools]
    problem = ''
    for attempt in range(3):
        if attempt:
            time.sleep(10 * attempt)
        # An empty directory keeps this repository's CLAUDE.md out of the prompt.
        with tempfile.TemporaryDirectory() as empty:
            try:
                run = subprocess.run(cmd, input=prompt, capture_output=True,
                                     text=True, timeout=timeout, cwd=empty)
            except subprocess.TimeoutExpired:
                problem = f'no answer in {timeout} s'
                continue
        try:
            reply = json.loads(run.stdout)
        except ValueError:
            problem = (run.stderr or run.stdout)[-500:]
            continue
        answer = reply.get('structured_output')
        if isinstance(answer, dict) and not reply.get('is_error'):
            if saved:
                with open(saved, 'w', encoding='utf-8') as f:
                    json.dump(answer, f)
            return answer
        problem = str(reply.get('result'))[:500]
    raise RuntimeError(f'Claude gave no usable answer: {problem}')


def obj(**props) -> dict:
    """JSON schema for an object with every property required."""
    return {'type': 'object', 'properties': props,
            'required': list(props), 'additionalProperties': False}


def arr(items: dict) -> dict:
    return {'type': 'array', 'items': items}


STR = {'type': 'string'}
BOOL = {'type': 'boolean'}
INT = {'type': 'integer'}
