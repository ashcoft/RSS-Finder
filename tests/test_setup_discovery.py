"""Tests for wiring reader discovery into the setup page."""

from frontend.frontend import discovery
from pol.reader.discover import FeedRef


class _Page:
    is_html = True
    text = '<html><body><div class="story"></div></body></html>'


class _Fetcher:
    def __init__(self, page=None):
        self.page = page
        self.calls = []

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        return self.page


def test_existing_feed_short_circuits_the_builder(monkeypatch):
    refs = [FeedRef(title='WorthPoint', url='https://example.com/feed',
                    type='application/rss+xml')]
    monkeypatch.setattr(discovery, 'find_feeds', lambda *a, **k: refs)
    called = []
    monkeypatch.setattr(discovery, 'suggest', lambda *a, **k: called.append(1))

    result = discovery.discover_for_setup('https://example.com/', fetcher=_Fetcher(_Page()))

    assert result['feeds'] == [{'title': 'WorthPoint',
                                'url': 'https://example.com/feed',
                                'type': 'application/rss+xml'}]
    assert result['ai'] is None
    assert called == []          # no model call when a feed was found


def test_discovery_failure_is_reported_not_raised(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError('403 from the site')

    monkeypatch.setattr(discovery, 'find_feeds', boom)
    result = discovery.discover_for_setup('https://example.com/', fetcher=_Fetcher(None),
                                          want_ai=False)
    assert result['feeds'] == []
    assert '403' in (result['error'] or '')


def test_ai_is_used_only_when_nothing_else_found(monkeypatch):
    monkeypatch.setattr(discovery, 'find_feeds', lambda *a, **k: [])
    monkeypatch.setattr(discovery, 'suggest', lambda url, html, **k: _Stub())
    result = discovery.discover_for_setup('https://example.com/', fetcher=_Fetcher(_Page()),
                                          want_ai=True)
    assert result['ai'] == {'feeds': [], 'selectors': {'item': 'div.story'},
                            'explanation': 'no feed'}


class _Stub:
    def as_dict(self):
        return {'feeds': [], 'selectors': {'item': 'div.story'}, 'explanation': 'no feed'}


def test_ai_disabled_by_default(monkeypatch):
    monkeypatch.setattr(discovery, 'find_feeds', lambda *a, **k: [])
    called = []
    monkeypatch.setattr(discovery, 'suggest', lambda *a, **k: called.append(1))
    monkeypatch.setattr(discovery, 'ai_config', lambda: {'enabled': False})
    result = discovery.discover_for_setup('https://example.com/', fetcher=_Fetcher(_Page()))
    assert result['ai'] is None
    assert called == []
