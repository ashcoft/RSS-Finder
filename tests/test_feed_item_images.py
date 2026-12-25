"""Tests for filling a missing feed-item image from the item's own page."""

import pytest

from pol import itemimage


class _Response:
    ok = True
    is_html = True

    def __init__(self, text, url='https://example.com/a'):
        self.text = text
        self.url = url


class _Fetcher:
    def __init__(self, pages=None, boom=None):
        self.pages = pages or {}
        self.boom = boom
        self.calls = []

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if self.boom:
            raise self.boom
        page = self.pages.get(url)
        return _Response(page, url) if page else None


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.delenv('POL_FILL_ITEM_IMAGES', raising=False)


def test_fills_the_missing_image_from_the_item_page():
    html = '<html><head><meta property="og:image" content="/cover.jpg"></head></html>'
    fetcher = _Fetcher({'https://example.com/a': html})
    items = [{'title': 'A', 'link': 'https://example.com/a'}]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert items[0]['image'] == 'https://example.com/cover.jpg'
    assert fetcher.calls == ['https://example.com/a']


def test_keeps_items_without_any_image():
    fetcher = _Fetcher({'https://example.com/a': '<html><body>no image here</body></html>'})
    items = [{'title': 'A', 'link': 'https://example.com/a'}]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert 'image' not in items[0]


def test_does_not_fetch_when_the_item_already_has_an_image():
    fetcher = _Fetcher()
    items = [{'link': 'https://example.com/a', 'image': 'https://example.com/x.jpg'}]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert items[0]['image'] == 'https://example.com/x.jpg'
    assert fetcher.calls == []


def test_a_failing_fetch_leaves_the_item_untouched():
    fetcher = _Fetcher(boom=TimeoutError('slow site'))
    items = [{'title': 'A', 'link': 'https://example.com/a'}]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert 'image' not in items[0]


def test_non_http_links_are_skipped():
    fetcher = _Fetcher()
    items = [{'link': 'mailto:a@example.com'}, {'link': 'javascript:void(0)'}]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert fetcher.calls == []


def test_lookup_count_is_capped():
    fetcher = _Fetcher()
    items = [{'link': 'https://example.com/%d' % i} for i in range(40)]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert len(fetcher.calls) <= 12


def test_can_be_switched_off(monkeypatch):
    monkeypatch.setenv('POL_FILL_ITEM_IMAGES', '0')
    fetcher = _Fetcher({'https://example.com/a': '<meta property="og:image" content="/c.jpg">'})
    items = [{'link': 'https://example.com/a'}]

    itemimage.fill_item_images(items, fetcher=fetcher)

    assert 'image' not in items[0]
    assert fetcher.calls == []
