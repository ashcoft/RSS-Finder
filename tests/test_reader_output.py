import json
import re
from datetime import UTC, datetime

import pytest

from pol.reader.model import Feed, Item
from pol.reader.output import format_feed, to_csv, to_html, to_json, to_rss


def _feed():
    return Feed(
        title='Example & Co',
        link='https://example.com/',
        description='Desc',
        language='en',
        url='https://example.com/feed',
        items=[
            Item(
                title='A <post>',
                link='https://example.com/a',
                id='a',
                summary='<p>Summary</p>',
                content='<p>Full <b>body</b></p>',
                date=datetime(2026, 11, 21, 10, tzinfo=UTC),
                author='Alice',
                images=['https://example.com/a.jpg'],
                enclosures=[{'url': 'https://example.com/a.jpg',
                              'type': 'image/jpeg', 'length': '10'}],
            )
        ],
    )


def test_to_rss_has_items_content_and_enclosure():
    rss = to_rss(_feed())
    assert '<rss' in rss
    assert 'A &lt;post&gt;' in rss
    assert '<content:encoded>' in rss
    assert 'Full <b>body</b>' in rss
    assert '<enclosure' in rss
    assert 'pubDate' in rss
    assert 'dc:creator' in rss


def test_to_json_is_json_feed():
    data = json.loads(to_json(_feed()))
    assert data['version'] == 'https://jsonfeed.org/version/1.1'
    assert data['title'] == 'Example & Co'
    assert data['items'][0]['content_html'].startswith('<p>Full')
    assert data['items'][0]['date_published'] == '2026-11-21T10:00:00Z'
    assert data['items'][0]['attachments'][0]['mime_type'] == 'image/jpeg'


def test_to_csv_has_header_and_row():
    rows = to_csv(_feed()).splitlines()
    assert rows[0] == 'title,link,date,author,content'
    assert 'A <post>' in rows[1]
    assert 'Full body' in rows[1]


def test_to_html_escapes_and_sanitizes():
    html = to_html(_feed())
    assert '<!DOCTYPE html>' in html
    assert 'A &lt;post&gt;' in html
    assert '<p>Full <b>body</b></p>' in html


def test_format_feed_content_types():
    assert format_feed(_feed(), 'rss')[1].startswith('application/rss+xml')
    assert format_feed(_feed(), 'json')[1].startswith('application/feed+json')
    assert format_feed(_feed(), 'csv')[1].startswith('text/csv')
    assert format_feed(_feed(), 'html')[1].startswith('text/html')


def test_jsonp_wraps_json():
    body, content_type = format_feed(_feed(), 'jsonp', callback='myCallback')
    assert body.startswith('myCallback({')
    assert body.rstrip().endswith(');')
    assert content_type.startswith('application/javascript')


@pytest.mark.parametrize('callback', ['bad-name', '1abc', 'a(b)'])
def test_jsonp_rejects_invalid_callbacks(callback):
    with pytest.raises(ValueError):
        format_feed(_feed(), 'jsonp', callback=callback)


def test_unknown_format_raises():
    with pytest.raises(ValueError):
        format_feed(_feed(), 'yaml')


def test_html_output_drops_unsafe_link_schemes():
    feed = _feed()
    feed.link = 'javascript:alert(1)'
    feed.items[0].link = 'javascript:alert(2)'
    html = to_html(feed)
    assert 'javascript:' not in html


def test_rss_output_drops_unsafe_link_schemes():
    feed = _feed()
    feed.link = 'javascript:alert(1)'
    feed.items[0].link = 'javascript:alert(2)'
    rss = to_rss(feed)
    assert 'javascript:' not in rss


def test_json_output_drops_unsafe_link_schemes():
    feed = _feed()
    feed.link = 'javascript:alert(1)'
    feed.items[0].link = 'javascript:alert(2)'
    data = json.loads(to_json(feed))
    assert 'home_page_url' not in data
    assert 'url' not in data['items'][0]


def test_csv_neutralizes_formula_cells():
    import csv
    import io

    feed = _feed()
    feed.items[0].title = '=1+1'
    feed.items[0].author = '@cmd'
    feed.items[0].content = '=SUM(A1)'
    rows = list(csv.reader(io.StringIO(to_csv(feed))))
    assert rows[1][0] == "'=1+1"
    assert rows[1][3] == "'@cmd"
    assert rows[1][4] == "'=SUM(A1)"


def test_rss_preserves_cdata_terminator():
    from pol.reader.parse import parse_feed

    feed = _feed()
    feed.items[0].images = []          # the image prefix is a separate concern
    feed.items[0].summary = 'a]]>b'
    feed.items[0].content = 'x]]>y'
    parsed = parse_feed(to_rss(feed).encode(), 'https://example.com/feed')
    assert parsed.items[0].summary == 'a]]>b'
    assert parsed.items[0].content == 'x]]>y'


def test_rss_self_link_points_at_the_feed_not_the_homepage():
    data = to_rss(_feed())
    assert 'rel="self"' in data
    assert 'href="https://example.com/feed"' in data
    assert '<link>https://example.com/</link>' in data


def test_rss_export_survives_a_malformed_feed_url():
    feed = _feed()
    feed.url = 'http://[bad/feed'
    data = to_rss(feed)
    assert '<link>https://example.com/</link>' in data
    assert 'rel="self"' not in data


def test_rss_puts_the_item_image_in_the_body_and_the_enclosure():
    feed = Feed(
        title='News',
        link='https://news.example/',
        url='https://news.example/feed',
        items=[Item(title='Post', link='https://news.example/post', id='p',
                    summary='Summary text',
                    images=['https://cdn.example/post.png'])],
    )
    rss = to_rss(feed)
    assert '<img src="https://cdn.example/post.png" alt="" />Summary text' in rss
    assert '<enclosure' in rss
    assert 'type="image/png"' in rss


def test_rss_does_not_repeat_an_enclosure_for_the_same_image():
    rss = to_rss(_feed())
    # description + content:encoded carry the body image, and only one enclosure
    assert rss.count('https://example.com/a.jpg') == 3
    assert rss.count('<enclosure') == 1


def test_rss_keeps_the_publisher_enclosure_before_the_cover():
    feed = Feed(
        title='Podcast', link='https://audio.example/', url='https://audio.example/feed',
        items=[Item(title='Episode', link='https://audio.example/1', id='1',
                    summary='Shownotes', images=['https://audio.example/cover.jpg'],
                    enclosures=[{'url': 'https://audio.example/1.mp3',
                                 'type': 'audio/mpeg', 'length': '1234'}])],
    )
    enclosures = re.findall(r'<enclosure [^>]*url="([^"]+)"', to_rss(feed))
    assert enclosures == ['https://audio.example/1.mp3',
                          'https://audio.example/cover.jpg']


def test_rss_drops_an_image_url_with_control_characters():
    feed = Feed(
        title='Broken', link='https://example.com/', url='https://example.com/feed',
        items=[Item(title='Post', link='https://example.com/p', id='p',
                    summary='Text', images=['https://example.com/a\x01.jpg'])],
    )
    rss = to_rss(feed)          # must not raise
    assert 'a\x01' not in rss
    assert '<img' not in rss


def test_rss_adds_the_cover_even_when_the_body_has_another_image():
    feed = Feed(
        title='Blog', link='https://example.com/', url='https://example.com/feed',
        items=[Item(title='Post', link='https://example.com/p', id='p',
                    summary='<img src="https://example.com/logo.png">Text',
                    images=['https://example.com/cover.jpg'])],
    )
    rss = to_rss(feed)
    assert '<img src="https://example.com/cover.jpg"' in rss
    assert 'logo.png' in rss


def test_rss_does_not_repeat_a_cover_the_body_already_shows():
    feed = Feed(
        title='Blog', link='https://example.com/', url='https://example.com/feed',
        items=[Item(title='Post', link='https://example.com/p', id='p',
                    summary='<img src="https://cdn.example/a.jpg?w=1&amp;h=2">Text',
                    images=['https://cdn.example/a.jpg?w=1&h=2'])],
    )
    rss = to_rss(feed)
    assert rss.count('a.jpg?w=1') == 2      # description + one enclosure


def test_rss_reads_src_past_a_data_src_attribute():
    feed = Feed(
        title='Lazy', link='https://example.com/', url='https://example.com/feed',
        items=[Item(title='Post', link='https://example.com/p', id='p',
                    summary='<img data-src="/placeholder.png" src="https://cdn.example/a.jpg">Text',
                    images=['https://cdn.example/a.jpg'])],
    )
    rss = to_rss(feed)
    assert rss.count('https://cdn.example/a.jpg') == 2   # body + one enclosure


def test_rss_ignores_a_src_mentioned_inside_alt_text():
    feed = Feed(
        title='Blog', link='https://example.com/', url='https://example.com/feed',
        items=[Item(title='Post', link='https://example.com/p', id='p',
                    summary='<img alt=\'see src="https://cdn.example/a.jpg"\' '
                            'src="https://cdn.example/other.jpg">Text',
                    images=['https://cdn.example/a.jpg'])],
    )
    assert '<img src="https://cdn.example/a.jpg"' in to_rss(feed)


def test_rss_reads_an_unquoted_src():
    feed = Feed(
        title='Blog', link='https://example.com/', url='https://example.com/feed',
        items=[Item(title='Post', link='https://example.com/p', id='p',
                    summary='<img src=https://cdn.example/a.jpg>Text',
                    images=['https://cdn.example/a.jpg'])],
    )
    assert to_rss(feed).count('https://cdn.example/a.jpg') == 2
