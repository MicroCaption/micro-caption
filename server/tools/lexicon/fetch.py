"""Downloads public pages and PDFs and turns them into plain text, with a cache."""

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

_AGENT = 'Mozilla/5.0 (compatible; lexicon-builder)'
_MAP_AGENT = 'lexicon-builder/1.0'   # map servers refuse browser-like names
_MAX_BYTES = 40_000_000


class _Page(HTMLParser):
    _SKIP = {'script', 'style', 'noscript', 'svg'}

    def __init__(self, base: str) -> None:
        super().__init__()
        self.base, self.text, self.links = base, [], []
        self._skip, self._href, self._label = 0, None, []

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip += 1
        elif tag == 'a':
            self._href, self._label = dict(attrs).get('href'), []
        elif tag not in ('b', 'i', 'em', 'strong', 'span', 'font', 'u'):
            self.text.append('\n')

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == 'a' and self._href:
            url = urllib.parse.urldefrag(urllib.parse.urljoin(self.base, self._href))[0]
            label = ' '.join(''.join(self._label).split())
            if url.startswith('http') and label:
                self.links.append([label[:120], url])
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        self.text.append(data)
        if self._href:
            self._label.append(data)


def _tidy(text: str) -> str:
    lines = (' '.join(line.split()) for line in text.splitlines())
    return '\n'.join(line for line in lines if line)


def get(url: str, cache: str, data: bytes | None = None) -> dict:
    """Return {'url', 'text', 'links'} for a page; raises OSError on failure."""
    key = hashlib.sha256(url.encode() + (data or b'')).hexdigest()[:20]
    path = os.path.join(cache, key + '.json')
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    if urllib.parse.urlsplit(url).scheme not in ('http', 'https'):
        raise OSError(f'not a web address: {url}')
    time.sleep(0.5)   # be gentle with small town web servers
    req = urllib.request.Request(url, data=data, headers={
        'User-Agent': _MAP_AGENT if data else _AGENT})
    with urllib.request.urlopen(req, timeout=180 if data else 60) as resp:
        final, body = resp.geturl(), resp.read(_MAX_BYTES)
        kind = resp.headers.get('Content-Type', '')
        charset = resp.headers.get_content_charset() or 'utf-8'
    if data and 'json' not in kind:   # an error page, sent as if it were a success
        raise OSError(f'reply was {kind!r}, not JSON')
    if data and b'"remark": "runtime error' in body:   # timed out part way: names missing
        raise OSError('the map server gave up part way')
    links: list = []
    if body[:5] == b'%PDF-':
        run = subprocess.run(['pdftotext', '-layout', '-', '-'],
                             input=body, capture_output=True, timeout=120)
        text = run.stdout.decode('utf-8', 'replace')
    elif 'json' in kind:
        text = body.decode(charset, 'replace')
    elif 'html' in kind or 'text' in kind:
        page = _Page(final)
        page.feed(body.decode(charset, 'replace'))
        text, links = ''.join(page.text), page.links
    else:
        raise OSError(f'unsupported content type {kind!r}')
    doc = {'url': final, 'links': links,
           'text': text if 'json' in kind else _tidy(text)}
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(doc, f)
    return doc


def site(url: str) -> str:
    return re.sub(r'^www\.', '', urllib.parse.urlsplit(url).hostname or '')
