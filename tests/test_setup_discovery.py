"""Tests for wiring reader discovery into the setup page."""

from frontend.frontend import discovery
from pol.reader.discover import FeedRef


class _Page:
    ok = True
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


def test_a_blocked_page_still_probes_the_well_known_paths(monkeypatch):
    """The motivating case: the homepage is 403 but /feed answers."""
    def blocked(*args, **kwargs):
        raise RuntimeError('403 from the page')

    refs = [FeedRef(title='WorthPoint', url='https://example.com/feed')]
    monkeypatch.setattr(discovery, 'find_feeds', blocked)
    monkeypatch.setattr(discovery, 'find_feeds_without_page', lambda *a, **k: refs)

    result = discovery.discover_for_setup('https://example.com/', fetcher=_Fetcher(None),
                                          want_ai=False)

    assert result['feeds'] == [{'title': 'WorthPoint',
                                'url': 'https://example.com/feed',
                                'type': ''}]
    assert result['fallback'] is None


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


def test_google_news_feed_uses_the_locale_of_an_indonesian_tld():
    url = discovery.google_news_feed('https://www.kompas.co.id/')
    assert url.startswith('https://news.google.com/rss/search?q=site%3Akompas.co.id')
    assert 'hl=id' in url and 'gl=ID' in url and 'ceid=ID:id' in url


def test_google_news_feed_keeps_a_dotcom_on_the_default_locale():
    # bisnis.com is Indonesian but the TLD says nothing, so default to en-US;
    # the reader can still read the Indonesian items.
    url = discovery.google_news_feed('https://www.bisnis.com/')
    assert 'site%3Abisnis.com' in url and 'hl=en-US' in url


def test_google_news_feed_defaults_to_us_english():
    url = discovery.google_news_feed('https://www.janes.com/defence-intelligence-insights')
    assert 'hl=en-US' in url and 'gl=US' in url and 'ceid=US:en' in url
    assert 'site%3Ajanes.com' in url


def test_google_news_feed_is_not_built_for_google_or_bare_hosts():
    assert discovery.google_news_feed('https://news.google.com/rss/search?q=x') == ''
    assert discovery.google_news_feed('http://localhost/') == ''


def test_fallback_offered_when_the_page_cannot_be_fetched(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError('502 from the bot challenge')

    monkeypatch.setattr(discovery, 'find_feeds', boom)
    monkeypatch.setattr(discovery, 'find_feeds_without_page', boom)
    result = discovery.discover_for_setup('https://www.bisnis.com/', fetcher=_Fetcher(None),
                                          want_ai=False)
    assert result['feeds'] == []
    assert result['fallback']['url'].startswith('https://news.google.com/rss/search')
    assert 'site%3Abisnis.com' in result['fallback']['url']
    assert 'could not be read' in result['fallback']['reason']


def test_fallback_offered_when_the_site_has_no_feed(monkeypatch):
    monkeypatch.setattr(discovery, 'find_feeds', lambda *a, **k: [])
    result = discovery.discover_for_setup('https://www.pikiran-rakyat.com/', fetcher=_Fetcher(None),
                                          want_ai=False)
    assert result['fallback'] is not None
    assert 'does not publish a feed' in result['fallback']['reason']


def test_no_fallback_when_a_feed_was_found(monkeypatch):
    refs = [FeedRef(title='WorthPoint', url='https://example.com/feed')]
    monkeypatch.setattr(discovery, 'find_feeds', lambda *a, **k: refs)
    result = discovery.discover_for_setup('https://example.com/', fetcher=_Fetcher(None))
    assert result['fallback'] is None


def test_the_google_news_fallback_is_served_through_the_reader():
    """Google's feed has no image; the reader adds one per item, so link there."""
    fallback = discovery.hosted_fallback(
        {'url': discovery.google_news_feed('https://blocked.example/'),
         'title': 'Google News: site:blocked.example'},
        'https://rss.example/')
    assert fallback['url'].startswith('https://rss.example/read?url=https%3A%2F%2Fnews.google.com')
    assert fallback['source_url'].startswith('https://news.google.com/rss/search')
    assert fallback['title'] == 'Google News: site:blocked.example'


def test_an_absent_fallback_stays_absent():
    assert discovery.hosted_fallback(None, 'https://rss.example/') is None
