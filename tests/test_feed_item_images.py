"""Tests for the non-blocking item image filler (cache + queue, never waits)."""

import pytest

from pol import itemimage


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv('POL_FILL_ITEM_IMAGES', raising=False)
    itemimage.clear_cache()
    yield
    itemimage.clear_cache()


def test_a_cached_image_is_applied_immediately(monkeypatch):
    itemimage._CACHE['https://example.com/a'] = ('https://example.com/c.jpg', 9e18)
    items = [{'link': 'https://example.com/a'}]

    itemimage.fill_item_images(items)

    assert items[0]['image'] == 'https://example.com/c.jpg'


def test_a_missing_image_is_queued_not_fetched_inline(monkeypatch):
    queued = []
    monkeypatch.setattr(itemimage, '_EXECUTOR', type('E', (), {
        'submit': staticmethod(lambda fn, url: queued.append(url))})())

    items = [{'link': 'https://example.com/a'}]
    itemimage.fill_item_images(items)

    assert queued == ['https://example.com/a']
    assert 'image' not in items[0]          # never blocks the feed build


def test_items_with_an_image_or_a_non_http_link_are_ignored(monkeypatch):
    queued = []
    monkeypatch.setattr(itemimage, '_EXECUTOR', type('E', (), {
        'submit': staticmethod(lambda fn, url: queued.append(url))})())

    items = [{'link': 'https://example.com/a', 'image': 'https://example.com/x.jpg'},
             {'link': 'mailto:a@example.com'},
             {'link': '/relative'}]
    itemimage.fill_item_images(items)

    assert queued == []


def test_lookups_are_capped(monkeypatch):
    queued = []
    monkeypatch.setattr(itemimage, '_EXECUTOR', type('E', (), {
        'submit': staticmethod(lambda fn, url: queued.append(url))})())
    monkeypatch.setattr(itemimage, 'MAX_INFLIGHT', 100)

    items = [{'link': 'https://example.com/%d' % i} for i in range(30)]
    itemimage.fill_item_images(items, max_lookups=5)

    assert len(queued) == 5


def test_can_be_switched_off(monkeypatch):
    monkeypatch.setenv('POL_FILL_ITEM_IMAGES', '0')
    queued = []
    monkeypatch.setattr(itemimage, '_EXECUTOR', type('E', (), {
        'submit': staticmethod(lambda fn, url: queued.append(url))})())

    itemimage.fill_item_images([{'link': 'https://example.com/a'}])

    assert queued == []


def test_safe_page_image_never_raises():
    assert itemimage.safe_page_image(None, '') == ''
    assert itemimage.safe_page_image('<meta property="og:image" content="http://[bad">', 'https://x/') == ''


def test_a_lookup_stores_the_image(monkeypatch):
    class _Resp:
        ok = True
        is_html = True
        url = 'https://example.com/a'
        text = '<meta property="og:image" content="/cover.jpg">'

    class _Fetcher:
        def __init__(self, **kwargs):
            pass

        def fetch(self, url, **kwargs):
            return _Resp()

    import pol.reader.http as http
    monkeypatch.setattr(http, 'Fetcher', _Fetcher)

    itemimage._lookup('https://example.com/a')

    assert itemimage._cached('https://example.com/a') == 'https://example.com/cover.jpg'
