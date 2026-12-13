"""Feed output formats: RSS 2.0 with content, Atom 1.0, JSON Feed 1.1."""

import json
import time

from lxml import etree
from scrapy.selector import Selector

import pol.feed as feed_module
from pol.feed import Feed, _image_lengths

PAGE = (
    '<html><head><title>My Blog</title></head><body>'
    '<article><h2><a href="/post-1">First post</a></h2>'
    '<div class="desc"><p>Body <b>one</b></p></div>'
    '<img src="/cover.jpg"></article>'
    '<article><h2><a href="/post-2">Second post</a></h2>'
    '<div class="desc"><p>Body two</p></div></article>'
    '</body></html>'
)

COVER = 'https://example.com/cover.jpg'


def _config(fmt):
    return {
        'id': 1,
        'uri': 'https://example.com/blog/',
        'xpath': '//article',
        'fields': {
            'title': 'h2/a/text()',
            'description': 'div[@class="desc"]',
            'link': 'h2/a/@href',
            'image': 'img[1]/@src',
        },
        'required': {
            'title': True, 'description': True, 'link': True, 'image': False,
        },
        'format': fmt,
    }


def _build(monkeypatch, fmt, page=PAGE):
    feed = Feed({})
    monkeypatch.setattr(feed, 'fill_time', lambda feed_id, items: 0)
    monkeypatch.setattr(
        'pol.feed._image_lengths', lambda urls: {COVER: '12345'})
    return feed.buildFeed(Selector(text=page), page, _config(fmt))


def test_rss_includes_content_ttl_and_real_enclosure_length(monkeypatch):
    body, count, _new = _build(monkeypatch, 'rss')

    assert count == 2
    root = etree.fromstring(body.encode('utf-8'))
    ns = {'content': 'http://purl.org/rss/1.0/modules/content/'}
    encoded = root.find('.//item/content:encoded', ns)
    assert encoded is not None
    assert '<b>one</b>' in (encoded.text or '')
    assert root.findtext('./channel/ttl') == '60'
    enclosure = root.find('.//item/enclosure')
    assert enclosure.get('length') == '12345'
    assert enclosure.get('type') == 'image/jpeg'


def test_atom_output_has_html_content_and_enclosure(monkeypatch):
    body, count, _new = _build(monkeypatch, 'atom')

    assert count == 2
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    root = etree.fromstring(body.encode('utf-8'))
    assert root.tag == '{http://www.w3.org/2005/Atom}feed'
    content = root.find('.//a:entry/a:content', ns)
    assert content is not None
    assert content.get('type') == 'html'
    assert '<b>one</b>' in (content.text or '')
    enclosure = root.find(".//a:entry/a:link[@rel='enclosure']", ns)
    assert enclosure.get('length') == '12345'
    author = root.find('.//a:author/a:name', ns)
    assert author is not None and author.text == 'RSS Finder'


def test_json_feed_output(monkeypatch):
    body, count, _new = _build(monkeypatch, 'json')

    assert count == 2
    data = json.loads(body)
    assert data['version'] == 'https://jsonfeed.org/version/1.1'
    assert data['title'] == 'My Blog'
    assert len(data['items']) == 2
    first = data['items'][0]
    assert first['url'] == 'https://example.com/post-1'
    assert '<b>one</b>' in first['content_html']
    assert first['attachments'][0]['size_in_bytes'] == 12345
    assert first['attachments'][0]['mime_type'] == 'image/jpeg'


def test_unknown_format_falls_back_to_rss(monkeypatch):
    body, _count, _new = _build(monkeypatch, 'nope')
    assert '<rss' in body


def _wait_for_cache(url, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with feed_module._LENGTH_LOCK:
            if url in feed_module._LENGTH_CACHE:
                return True
        time.sleep(0.01)
    return False


def test_image_lengths_warms_the_cache_without_blocking(monkeypatch, http_server):
    calls = []

    def route(method, handler):
        calls.append(method)
        return (200, {'Content-Type': 'image/jpeg'}, b'x' * 42)

    http_server.routes['/cover.jpg'] = route
    monkeypatch.setattr('pol.feed.assert_public_url', lambda url: url)
    monkeypatch.setattr('pol.feed._LENGTH_CACHE', {})
    monkeypatch.setattr('pol.feed._LENGTH_INFLIGHT', set())

    url = http_server.base_url + '/cover.jpg'
    # The reactor path returns before the HEAD completes.
    assert _image_lengths([url]) == {}
    assert _wait_for_cache(url)
    assert _image_lengths([url]) == {url: '42'}
    assert calls == ['HEAD']


def test_image_lengths_falls_back_to_zero(monkeypatch, http_server):
    monkeypatch.setattr('pol.feed.assert_public_url', lambda url: url)
    monkeypatch.setattr('pol.feed._LENGTH_CACHE', {})
    monkeypatch.setattr('pol.feed._LENGTH_INFLIGHT', set())

    url = http_server.base_url + '/missing.jpg'
    assert _image_lengths([url]) == {}
    assert _wait_for_cache(url)
    assert _image_lengths([url]) == {url: '0'}


def test_feed_drops_active_content(monkeypatch):
    page = (
        '<html><head><title>F</title></head><body><article>'
        '<h2><a href="/p">P</a></h2>'
        '<div class="desc"><p>ok</p><script>alert(1)</script>'
        '<iframe src="https://evil.test/"></iframe></div>'
        '</article></body></html>'
    )
    body, _count, _new = _build(monkeypatch, 'rss', page)

    root = etree.fromstring(body.encode('utf-8'))
    desc = root.find('.//item/description').text
    assert 'alert(1)' not in desc
    assert '<script' not in desc
    assert '<iframe' not in desc
    assert '<p>ok</p>' in desc
