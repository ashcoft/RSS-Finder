"""Serialisers for the feed formats RSS Finder publishes.

RSS 2.0 is the historical format. Atom 1.0 and JSON Feed 1.1 are generated
from the same normalised entry list, so the content of a feed does not depend
on the format a reader asks for.
"""

import json
import re
from datetime import UTC
from html import unescape

from feedgenerator import Atom1Feed, Enclosure, Rss201rev2Feed

RSS = 'rss'
ATOM = 'atom'
JSON = 'json'

CONTENT_TYPES = {
    RSS: 'text/xml; charset=utf-8',
    ATOM: 'application/atom+xml; charset=utf-8',
    JSON: 'application/feed+json; charset=utf-8',
}

JSON_FEED_VERSION = 'https://jsonfeed.org/version/1.1'
CONTENT_NAMESPACE = 'http://purl.org/rss/1.0/modules/content/'


class RssContentFeed(Rss201rev2Feed):
    """RSS 2.0 plus the content module's full-content element."""

    def add_item_elements(self, handler, item):
        super().add_item_elements(handler, item)
        if item.get('content'):
            handler.startElement(
                'content:encoded', {'xmlns:content': CONTENT_NAMESPACE})
            handler.characters(item['content'])
            handler.endElement('content:encoded')


def _enclosures(entry):
    if not entry.get('image'):
        return []
    return [Enclosure(
        entry['image'],
        entry.get('image_length') or '0',
        entry.get('image_mime') or 'image/jpeg',
    )]


def _add_entries(feed, entries):
    for entry in entries:
        feed.add_item(
            title=entry['title'],
            link=entry['link'],
            unique_id=entry['link'],
            description=entry['description'],
            content=entry.get('content'),
            enclosures=_enclosures(entry),
            pubdate=entry.get('pubdate'),
        )


def build_rss(feed_config, entries, feed_uri):
    feed = RssContentFeed(
        title=feed_config['title'],
        link=feed_uri,
        description=feed_config['description'],
        language=feed_config.get('language', 'en'),
        ttl=feed_config.get('ttl'),
    )
    _add_entries(feed, entries)
    return feed.writeString('utf-8')


def build_atom(feed_config, entries, feed_uri):
    feed = Atom1Feed(
        title=feed_config['title'],
        link=feed_uri,
        description=feed_config['description'],
        language=feed_config.get('language', 'en'),
        feed_guid=feed_uri,
        author_name=feed_config.get('author_name', 'RSS Finder'),
    )
    _add_entries(feed, entries)
    return feed.writeString('utf-8')


def _summary(value):
    text = re.sub(r'<[^>]+>', ' ', value or '')
    return re.sub(r'\s+', ' ', unescape(text)).strip()


def _json_item(entry):
    item = {
        'id': entry['link'],
        'url': entry['link'],
        'title': entry['title'],
        'content_html': entry.get('content') or entry['description'] or '',
    }
    summary = _summary(entry['description'])
    if summary:
        item['summary'] = summary
    if entry.get('pubdate'):
        item['date_published'] = entry['pubdate'].astimezone(UTC).isoformat()
    if entry.get('image'):
        item['image'] = entry['image']
        attachment = {
            'url': entry['image'],
            'mime_type': entry.get('image_mime') or 'image/jpeg',
        }
        length = entry.get('image_length')
        if length and length.isdigit() and int(length) > 0:
            attachment['size_in_bytes'] = int(length)
        item['attachments'] = [attachment]
    return item


def build_json(feed_config, entries, feed_uri):
    data = {
        'version': JSON_FEED_VERSION,
        'title': feed_config['title'],
        'home_page_url': feed_uri,
        'description': feed_config['description'],
        'language': feed_config.get('language', 'en'),
        'items': [_json_item(entry) for entry in entries],
    }
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


BUILDERS = {RSS: build_rss, ATOM: build_atom, JSON: build_json}
