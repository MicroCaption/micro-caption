"""The login must fail closed: no half-configured or stale access."""
import urllib.error
import urllib.request

import pytest

import main
from microcaption.output.webvtt_server import WebVTTServer, _AuthManager

GOOD = {'enabled': True, 'google_client_id': 'id', 'google_client_secret': 's',
        'session_secret': 'k' * 64, 'allowed_emails': ['joe@example.com']}


@pytest.mark.parametrize('key', ['google_client_id', 'google_client_secret',
                                 'session_secret', 'allowed_emails'])
def test_incomplete_setup_is_refused(key):
    with pytest.raises(ValueError, match=key):
        _AuthManager({**GOOD, key: ''})


def test_only_listed_emails_get_in():
    server = WebVTTServer({'host': '127.0.0.1', 'port': 18766}, auth_cfg=GOOD)
    server.start()
    try:
        def status(cookie):
            req = urllib.request.Request('http://127.0.0.1:18766/api/sessions',
                                         headers={'Cookie': cookie})
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code

        cookie = lambda who: 'mc_session=' + _AuthManager(GOOD).make_cookie(who)
        assert status('') == 401
        assert status(cookie('joe@example.com')) == 200
        assert status(cookie('stranger@example.com')) == 401
    finally:
        server.stop()


def test_environment_settings(monkeypatch):
    monkeypatch.setenv('MC_AUTH_ENABLED', 'false')
    monkeypatch.setenv('MC_AUTH_ALLOWED_EMAILS', 'a@x.com, b@x.com')
    cfg = {'auth': {'enabled': True}}
    main._apply_env_overrides(cfg)
    assert cfg['auth'] == {'enabled': False,
                           'allowed_emails': ['a@x.com', 'b@x.com']}
