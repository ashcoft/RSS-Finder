import concurrent.futures
import datetime
import hashlib
import html
import mimetypes
import re
import threading
import time
import urllib.request
from contextlib import closing
from hashlib import md5

import six
import w3lib.html
import w3lib.url
from dateutil import parser as date_parser
from lxml import etree
from lxml import html as lxml_html
from twisted.logger import Logger

from settings import DOWNLOADER_USER_AGENT

from .db import get_conn
from .feedformats import BUILDERS, RSS
from .itemimage import fill_item_images
from .reader.safety import assert_public_url

log = Logger()

# Covers on a list page are often painted by JavaScript, so the picked image
# xpath finds nothing. Fall back to each item's own page (social-card image).
MAX_IMAGE_LOOKUPS = 12
IMAGE_LOOKUP_TIMEOUT = 5
IMAGE_LOOKUP_BUDGET = 20.0


def _fingerprint(*parts):
    """128-bit content fingerprint used to detect duplicate posts.

    Fits the legacy CHAR(32) posts.md5sum column; not security sensitive."""
    digest = hashlib.blake2b(digest_size=16)
    for part in parts:
        digest.update(part.encode('utf-8'))
    return digest.hexdigest()


def _as_text(value):
    return value.decode('utf-8') if isinstance(value, bytes) else value


# XML 1.0 cannot represent these code points. feedgenerator raises on C0
# controls, and a lone surrogate or non-character produces output no XML
# parser accepts, so drop them before serialising the feed.
_XML_INVALID_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
_URL_SCHEME_RE = re.compile(r'^([a-z][a-z0-9+.-]*):', re.IGNORECASE)
# Browsers strip leading/trailing C0 controls and spaces and remove tabs,
# newlines and carriage returns throughout a URL. Interior spaces are kept,
# so a relative path like `Chapter 1: Introduction.html` must stay relative.
_URL_EDGE_CONTROL_RE = re.compile(r'^[\x00-\x20\x7f]+|[\x00-\x20\x7f]+$')
_URL_INTERNAL_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_URL_ATTRS = frozenset({
    'href', 'src', 'poster', 'action', 'background',
    'data-src', 'data-original', 'data-lazy-src',
})


def _xml_text(value):
    if value is None:
        return ''
    return _XML_INVALID_RE.sub('', _as_text(value))


def _url_scheme(value):
    cleaned = _URL_EDGE_CONTROL_RE.sub('', _as_text(value or ''))
    cleaned = _URL_INTERNAL_CONTROL_RE.sub('', cleaned)
    match = _URL_SCHEME_RE.match(cleaned)
    return match.group(1).lower() if match else ''


def _safe_url(value):
    """Return value only when it is an absolute http(s) URL."""
    value = (value or '').strip()
    if _url_scheme(value) not in ('http', 'https'):
        return ''
    try:
        parts = six.moves.urllib.parse.urlsplit(value)
    except ValueError:
        return ''
    return value if parts.netloc else ''


def _usable_url(value):
    """Accept http(s) URLs and relative references, reject file:/javascript:/data:."""
    value = (value or '').strip()
    if _url_scheme(value):
        return bool(_safe_url(value))
    return not value.lower().startswith(('javascript:', 'data:', 'vbscript:'))


def _parse_srcset(value):
    """Yield ``(url, descriptor)`` pairs using HTML srcset candidate boundaries."""
    text = _as_text(value or '')
    position = 0
    length = len(text)
    while position < length:
        while position < length and (text[position].isspace() or text[position] == ','):
            position += 1
        if position >= length:
            break

        start = position
        while position < length and not text[position].isspace():
            position += 1
        raw_url = text[start:position]
        url = raw_url.rstrip(',')
        if not url:
            continue

        if raw_url.endswith(','):
            # The comma ended this candidate, so it has no descriptor.
            descriptor = ''
        else:
            descriptor_start = position
            depth = 0
            while position < length:
                char = text[position]
                if char == '(':
                    depth += 1
                elif char == ')' and depth:
                    depth -= 1
                elif char == ',' and not depth:
                    break
                position += 1
            descriptor = text[descriptor_start:position].strip()
            if position < length and text[position] == ',':
                position += 1

        yield url, descriptor


def _sanitize_srcset(value):
    candidates = []
    for url, descriptor in _parse_srcset(value):
        if _usable_url(url):
            candidates.append((url + ' ' + descriptor).strip())
    return ', '.join(candidates)


def _sanitize_urls(fragment):
    """Strip event handlers and non-http(s) URLs from description markup."""
    if not fragment or '<' not in fragment:
        return fragment
    try:
        root = lxml_html.fragment_fromstring(fragment, create_parent='div')
    except (etree.ParserError, ValueError, TypeError):
        return fragment

    changed = False
    for element in root.iter():
        for attr in list(element.attrib):
            lowered = attr.lower()
            if lowered.startswith('on') or lowered == 'srcdoc':
                del element.attrib[attr]
                changed = True
            elif lowered == 'srcset':
                value = _sanitize_srcset(element.get(attr))
                if value:
                    element.set(attr, value)
                else:
                    del element.attrib[attr]
                changed = True
            elif lowered in _URL_ATTRS:
                value = element.get(attr) or ''
                if _usable_url(value):
                    continue
                del element.attrib[attr]
                changed = True
    if not changed:
        return fragment
    return html.escape(root.text or '') + ''.join(
        etree.tostring(child, encoding='unicode', method='html') for child in root)


_ACTIVE_TAGS = frozenset({'script', 'iframe', 'embed', 'object', 'noscript'})


def _strip_active_content(fragment):
    """Drop elements a feed reader would execute or embed.

    The description is republished as content:encoded, Atom content and JSON
    Feed content_html, which readers render as HTML, so active markup must not
    survive even though the RSS description tolerated it.
    """
    if not fragment or '<' not in fragment:
        return fragment
    try:
        root = lxml_html.fragment_fromstring(fragment, create_parent='div')
    except (etree.ParserError, ValueError, TypeError):
        return fragment

    removed = False
    for element in list(root.iter()):
        if not isinstance(element.tag, str):
            continue
        if element.tag.lower() not in _ACTIVE_TAGS:
            continue
        if element.getparent() is not None:
            element.drop_tree()
            removed = True
    if not removed:
        return fragment
    return html.escape(root.text or '') + ''.join(
        etree.tostring(child, encoding='unicode', method='html') for child in root)


def _normalize_images(fragment, base_url):
    """Give lazy-loaded and relative <img> tags a usable absolute src."""
    if '<img' not in fragment:
        return fragment
    try:
        root = lxml_html.fragment_fromstring(fragment, create_parent='div')
    except (etree.ParserError, ValueError):
        return fragment
    changed = False
    for img in root.iter('img'):
        src = img.get('src') or ''
        lazy_src = img.get('data-src') or img.get('data-original') or img.get('data-lazy-src')
        if lazy_src and (not src or src.lower().startswith('data:')):
            src = lazy_src
            img.set('src', src)
            changed = True
        if src and base_url and not re.match(r'^(?:[a-z][a-z0-9+.-]*:|//)', src, re.I):
            try:
                src = six.moves.urllib.parse.urljoin(base_url, src)
            except ValueError:
                src = ''
            if src:
                img.set('src', src)
            else:
                img.attrib.pop('src', None)
            changed = True
        if src and not _usable_url(src):
            del img.attrib['src']
            changed = True
        if 'loading' in img.attrib:
            del img.attrib['loading']
            changed = True
    if not changed:
        return fragment
    return html.escape(root.text or '') + ''.join(
        etree.tostring(child, encoding='unicode', method='html') for child in root)


def _legacy_normalize_images(fragment, base_url):
    """Pre-sanitizer image normalization, kept only for stable fallback GUIDs.

    Do not add URL filtering, text escaping or a case-insensitive ``data:``
    check here: existing link-less posts were identified by this exact output,
    so changing it republishes them.
    """
    if '<img' not in fragment:
        return fragment
    try:
        root = lxml_html.fragment_fromstring(fragment, create_parent='div')
    except (etree.ParserError, ValueError):
        return fragment
    changed = False
    for img in root.iter('img'):
        src = img.get('src') or ''
        lazy_src = img.get('data-src') or img.get('data-original') or img.get('data-lazy-src')
        if lazy_src and (not src or src.startswith('data:')):
            src = lazy_src
            img.set('src', src)
            changed = True
        if src and base_url and not re.match(r'^(?:[a-z][a-z0-9+.-]*:|//)', src, re.I):
            try:
                img.set('src', six.moves.urllib.parse.urljoin(base_url, src))
            except ValueError:
                return fragment
            changed = True
        if 'loading' in img.attrib:
            del img.attrib['loading']
    if not changed:
        return fragment
    return (root.text or '') + ''.join(
        etree.tostring(child, encoding='unicode', method='html') for child in root)


def _parse_date(value):
    """Parse a human-readable date from a page into an aware datetime."""
    if not value:
        return None
    text = re.sub(r'<[^>]+>', ' ', value)
    # dateutil fills missing parts from its default, which would give an
    # unchanged article a new date on every refresh. Parse with two different
    # defaults and only accept values whose day, month and year are explicit.
    try:
        first = date_parser.parse(text, fuzzy=True, default=datetime.datetime(2000, 1, 1))
        second = date_parser.parse(text, fuzzy=True, default=datetime.datetime(2001, 2, 2))
    except (ValueError, OverflowError, TypeError):
        return None
    if (first.year, first.month, first.day) != (second.year, second.month, second.day):
        return None
    if first.tzinfo is None:
        first = first.replace(tzinfo=datetime.UTC)
    return first


def _as_utc(value):
    if not value:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


def _image_mime(url):
    try:
        path = six.moves.urllib.parse.urlsplit(url).path
    except ValueError:
        return 'image/jpeg'
    mime, _ = mimetypes.guess_type(path)
    return mime if mime and mime.startswith('image/') else 'image/jpeg'


_LENGTH_CACHE = {}
_LENGTH_INFLIGHT = set()
_LENGTH_LOCK = threading.Lock()
_LENGTH_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=8, thread_name_prefix='feed-length')
_LENGTH_TTL = 24 * 60 * 60
_LENGTH_FAILURE_TTL = 60 * 60
_MAX_LENGTH_INFLIGHT = 64
_LENGTH_TIMEOUT = 2


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-check redirect targets and keep HEAD for the redirected request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        assert_public_url(newurl)
        redirected = super().redirect_request(
            req, fp, code, msg, headers, newurl)
        if redirected is not None:
            # CPython builds the redirected request without a method, so it
            # would default to GET and download the image body.
            redirected.method = req.method
        return redirected


def _head_content_length(url):
    assert_public_url(url)
    opener = urllib.request.build_opener(_GuardedRedirectHandler())
    request = urllib.request.Request(
        url, method='HEAD', headers={'User-Agent': DOWNLOADER_USER_AGENT})
    with opener.open(request, timeout=_LENGTH_TIMEOUT) as response:
        value = response.headers.get('Content-Length')
    if value and value.isdigit() and int(value) > 0:
        return str(int(value))
    return '0'


def _fetch_length(url):
    try:
        length = _head_content_length(url)
    except Exception:  # noqa: BLE001 - a failed HEAD must not break the feed
        length = '0'
    ttl = _LENGTH_TTL if length != '0' else _LENGTH_FAILURE_TTL
    with _LENGTH_LOCK:
        if len(_LENGTH_CACHE) > 4096:
            _LENGTH_CACHE.clear()
        _LENGTH_CACHE[url] = (time.monotonic() + ttl, length)
        _LENGTH_INFLIGHT.discard(url)


def _image_lengths(urls):
    """Return the cached ``{url: content_length}`` for the image URLs.

    This runs on the Twisted reactor thread, so it never waits for the network.
    Uncached URLs are queued on a small worker pool and picked up on the next
    request; until then the enclosure length falls back to ``0``.
    """
    now = time.monotonic()
    lengths = {}
    with _LENGTH_LOCK:
        for url in urls:
            if not url:
                continue
            cached = _LENGTH_CACHE.get(url)
            if cached and cached[0] > now:
                lengths[url] = cached[1]
            elif (url not in _LENGTH_INFLIGHT
                  and len(_LENGTH_INFLIGHT) < _MAX_LENGTH_INFLIGHT):
                _LENGTH_INFLIGHT.add(url)
                try:
                    _LENGTH_EXECUTOR.submit(_fetch_length, url)
                except RuntimeError:
                    _LENGTH_INFLIGHT.discard(url)
    return lengths


class Feed:

    url_hash_regexp = re.compile('(#.*)?$')

    POST_TIME_DISTANCE = 15 # minutes, RSS Feed Reader skip same titles created in 10 min interval

    FIELD_IDS = {'title': 1, 'description': 2, 'link': 3, 'date': 4, 'image': 5}

    def __init__(self, db_creds):
        self.db_creds = db_creds


    def save_post(self, conn, created, feed_id, post_fields):
        with conn.cursor() as cur:
            cur.execute("""insert into frontend_post (md5sum, created, feed_id)
                            values (%s, %s, %s) returning id""",
                        (bytes.fromhex(post_fields['md5']), created, feed_id))
            post_id = cur.fetchone()[0]
            log.info('Post saved id:{id!r}', id=post_id)
            return post_id

    def fill_time(self, feed_id, items):
        if not items:
            return 0

        new_post_cnt = 0
        for item in items:
            item['md5'] = _fingerprint(
                *[item[key] for key in ['title', 'description', 'link'] if key in item])

        #fetch dates from db
        fetched_dates = {}
        with closing(get_conn(self.db_creds)) as conn:
            with conn.cursor() as cur:
                hashes = [bytes.fromhex(item['md5']) for item in items]

                cur.execute("""select encode(p.md5sum, 'hex'), p.created, p.id
                               from frontend_post p
                               where p.md5sum = any(%s)
                               and p.feed_id=%s""", (hashes, feed_id))
                rows = cur.fetchall()
                log.debug('Selected {count!r} posts', count=len(rows))
                for row in rows:
                    md5hash = row[0]
                    created = row[1]
                    post_id = row[2]
                    fetched_dates[md5hash] = created

            cur_time = datetime.datetime.utcnow()
            saved_times = {}
            for item in items:
                if item['md5'] in fetched_dates:
                    item['time'] = fetched_dates[item['md5']]
                else:
                    if item['md5'] in saved_times:
                        item['time'] = saved_times[item['md5']]
                    else:
                        self.save_post(conn, cur_time, feed_id, item)
                        saved_times[item['md5']] = cur_time
                        item['time'] = cur_time
                        new_post_cnt += 1
                    cur_time -= datetime.timedelta(minutes=self.POST_TIME_DISTANCE)
        return new_post_cnt

    IMAGE_ATTRIBUTES = ('data-src', 'data-original', 'data-lazy-src', 'src')

    def _fill_item_images(self, items, feed_config, fetcher=None):
        """Give items an image when their own page has one (see pol.itemimage)."""
        del feed_config  # the xpath already ran; this only fills the gaps
        return fill_item_images(items, fetcher=fetcher)

    def _extract_image(self, node, xpath):
        matches = node.xpath(xpath)
        if not matches:
            return None
        # Prefer lazy-loading attributes: src is often a placeholder.
        for attr in self.IMAGE_ATTRIBUTES:
            for value in matches.xpath('@' + attr).extract():
                if self._usable_image(value):
                    return value
        for value in matches.extract():
            if self._usable_image(value):
                return value
        return None

    @staticmethod
    def _usable_image(value):
        value = (value or '').strip()
        if not value or '<' in value or value.lower().startswith('data:'):
            return False
        try:
            scheme = six.moves.urllib.parse.urlsplit(value).scheme.lower()
        except ValueError:
            return False
        return scheme in ('', 'http', 'https')

    def _build_link(self, html, doc_url, url):
        url = _xml_text(url)
        if not url:
            return ''
        try:
            base_url = w3lib.html.get_base_url(html, doc_url)
        except ValueError:
            base_url = doc_url
        try:
            resolved = six.moves.urllib.parse.urljoin(base_url, url)
        except ValueError:
            return ''
        return resolved if _usable_url(resolved) else ''

    def buildFeed(self, selector, page_unicode, feed_config):
        selector.remove_namespaces()

        selector = selector
        tree = selector.root.getroottree()
        # get data from html
        items = []
        for node in selector.xpath(feed_config['xpath']):
            item = {}
            required_count = 0
            required_found = 0
            for field_name in ['title', 'description', 'link', 'date', 'image']:
                if field_name not in feed_config['fields']:
                    continue

                required = feed_config['required'][field_name]
                if required:
                    required_count += 1

                if field_name == 'image':
                    value = self._extract_image(node, feed_config['fields']['image'])
                else:
                    extracted = node.xpath(feed_config['fields'][field_name]).extract()
                    value = ''.join(extracted) if extracted else None
                    if field_name == 'link' and value:
                        value = self._build_link(page_unicode, feed_config['uri'], value)

                if value:
                    item[field_name] = _xml_text(value)
                    if required:
                        required_found += 1

            if required_count == required_found:
                items.append(item)

        items = self._fill_item_images(items, feed_config)

        title = selector.xpath('//title/text()').extract_first()

        #build feed
        feed_uri = _xml_text(feed_config['uri'])
        feed_title = _xml_text(title) if title else 'RSS Finder: ' + feed_uri
        feed_description = _xml_text("Generated by RSS Finder.\n" +
            "Source page: " + feed_uri)
        new_post_cnt = self.fill_time(feed_config['id'], items)

        try:
            base_url = w3lib.html.get_base_url(page_unicode, feed_config['uri'])
        except ValueError:
            base_url = feed_config['uri']

        entries = []
        for item in items:
            title = item['title'] if 'title' in item else ''
            title = _xml_text(re.sub(r'<[^>]+>', '', title)).strip()
            raw_desc = item['description'] if 'description' in item else ''
            desc = _xml_text(_strip_active_content(
                _sanitize_urls(_normalize_images(raw_desc, base_url))))
            # Keep the fallback GUID on the legacy description pipeline. Only
            # the published description is sanitized, so a sanitizer change
            # does not make readers treat an old post as new.
            try:
                legacy_desc = _legacy_normalize_images(raw_desc, base_url)
            except ValueError:
                legacy_desc = raw_desc
            image = item.get('image')
            if image:
                image = self._build_link(page_unicode, feed_config['uri'], image)
                # Only absolute http(s) images can become enclosures.
                if not _safe_url(image):
                    image = ''
                else:
                    if image not in legacy_desc:
                        legacy_desc = ('<img src="%s" alt="" />' % html.escape(image)
                                       + legacy_desc)
                    if image not in desc:
                        desc = ('<img src="%s" alt="" />'
                                % html.escape(image, quote=True) + desc)
            # The page's own date wins; otherwise fill_time() supplies the
            # stored first-seen timestamp. Never "now": that would change the
            # item -- and the feed's ETag -- on every fetch.
            published = _parse_date(item.get('date')) or _as_utc(item.get('time'))
            if 'link' in item:
                link = _xml_text(item['link'])
                if not _usable_url(link):
                    link = ''
            else:
                # md5 keeps published identities of link-less items stable.
                identity = _xml_text(title + legacy_desc)
                if not identity:
                    identity = _xml_text((item.get('date') or '') + (item.get('image') or ''))
                fragment = md5(identity.encode('utf-8'), usedforsecurity=False).hexdigest()  # nosec B324  # nosemgrep
                link = self.url_hash_regexp.sub('#' + fragment, feed_uri)
            entries.append({
                'title': title,
                'link': link,
                'description': desc,
                'content': desc,
                'pubdate': published,
                'image': image or '',
            })

        lengths = _image_lengths([entry['image'] for entry in entries])
        for entry in entries:
            if entry['image']:
                entry['image_length'] = lengths.get(entry['image'], '0')
                entry['image_mime'] = _image_mime(entry['image'])

        fmt = (feed_config.get('format') or RSS).lower()
        if fmt not in BUILDERS:
            fmt = RSS
        body = BUILDERS[fmt](
            {'title': feed_title, 'description': feed_description,
             'language': 'en', 'ttl': 60},
            entries, feed_uri)
        return [body, len(items), new_post_cnt]

    def getFeedData(self, feed_id):
        # get url, xpathes
        feed = {}

        with closing(get_conn(self.db_creds, dict_result=True)) as conn:
            with conn.cursor() as cur:
                cur.execute("""select f.uri, f.xpath as feed_xpath, fi.name, ff.xpath, fi.required
                               from frontend_feed f
                               right join frontend_feedfield ff on ff.feed_id=f.id
                               left join frontend_field fi on fi.id=ff.field_id
                               where f.id=%s""", (feed_id,))
                rows = cur.fetchall()

                for row in rows:
                    if not feed:
                        feed['id'] = feed_id
                        feed['uri'] = row['uri']
                        feed['xpath'] = _as_text(row['feed_xpath'])
                        feed['fields'] = {}
                        feed['required'] = {}
                    feed['fields'][row['name']] = _as_text(row['xpath'])
                    feed['required'][row['name']] = row['required']

        if feed:
            return [feed['uri'], feed]
        else:
            return 'Feed generator error: config of feed is empty'
