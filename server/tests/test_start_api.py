"""What POST /api/start accepts, over real HTTP with a stub session starter."""
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

from microcaption.output.webvtt_server import WebVTTServer

PORT = 18765


@pytest.fixture(scope='module')
def started():
    calls = []

    def start(url, dest, captions):
        calls.append((url, dest, captions))
        return 'abc'

    server = WebVTTServer({'host': '127.0.0.1', 'port': PORT},
                          start_callback=start,
                          config_snapshot={'auth': {'enabled': False,
                                                    'session_secret': 'x'}})
    server.start()
    yield calls
    server.stop()


def post(**form):
    req = urllib.request.Request(
        f'http://127.0.0.1:{PORT}/api/start',
        data=urllib.parse.urlencode(form).encode())
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


@pytest.mark.parametrize('url,dest', [
    ('sdi://0', 'rtmp://localhost:1935/live/captioned'),
    ('srt://10.0.0.2:9000', 'srt://10.0.0.3:9000'),
    ('https://youtu.be/x', ''),
])
def test_network_addresses_start(started, url, dest):
    started.clear()
    assert post(url=url, dest=dest, captions='burn')[0] == 200
    assert started == [(url, dest, 'burn')]


def test_sdi_output_starts_with_closed_captions(started):
    started.clear()
    assert post(url='sdi://0', dest='sdi://1')[0] == 200
    assert started == [('sdi://0', 'sdi://1', 'embed')]


@pytest.mark.parametrize('dest,captions', [
    ('sdi://1', 'burn'), ('sdi://', 'embed'), ('sdi://one', 'embed')])
def test_bad_sdi_outputs_are_refused(started, dest, captions):
    started.clear()
    assert post(url='sdi://0', dest=dest, captions=captions)[0] == 400
    assert not started


@pytest.mark.parametrize('url,dest', [
    ('sdi://0', '/home/someone/.bashrc'),
    ('sdi://0', 'file:///tmp/x.ts'),
    ('file:///etc/passwd', 'rtmp://example.com/a/b'),
])
def test_local_files_are_refused(started, url, dest):
    started.clear()
    assert post(url=url, dest=dest)[0] == 400
    assert started == []


def test_config_leaves_out_secrets(started):
    with urllib.request.urlopen(f'http://127.0.0.1:{PORT}/api/config') as r:
        assert json.load(r)['auth'] == {'enabled': False}
