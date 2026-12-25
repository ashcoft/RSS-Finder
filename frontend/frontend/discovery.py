"""Feed discovery for the setup page.

The builder asks a user to pick elements from a page, which is the wrong first
step when the site already publishes a feed. Discovery runs before the builder:
it tries the same candidates the reader uses, and when the page is readable but
publishes nothing it can ask the configured model for hints.

Everything here is best effort: a slow or hostile site must never stop the
setup page from rendering.
"""

from __future__ import annotations

import os
import sys
from urllib.parse import quote, urlsplit

# Django runs from /app/frontend, so the project root (which holds ``pol``) is not
# on sys.path at import time. Without this the module fails to import during
# ``manage.py check`` and the container crash-loops.
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from pol.reader.ai_suggest import config as ai_config  # noqa: E402
from pol.reader.ai_suggest import suggest  # noqa: E402
from pol.reader.discover import find_feeds  # noqa: E402
from pol.reader.http import Fetcher  # noqa: E402

FETCH_TIMEOUT = 8
MAX_SIZE = 2 * 1024 * 1024
LIMIT = 5

GOOGLE_NEWS = 'https://news.google.com/rss/search?q={query}&hl={hl}&gl={gl}&ceid={ceid}'

# Sites behind a bot challenge (Cloudflare "Just a moment...", Akamai, ...) or
# without any feed still appear in Google News. That search is a legal, stable
# RSS endpoint per domain, so it is the fallback instead of hand-adding feed
# URLs for every blocked site.
REGIONS = (
    (('.co.id', '.id'), 'id', 'ID'),
    (('.co.uk', '.uk'), 'en-GB', 'GB'),
    (('.co.jp', '.jp'), 'ja', 'JP'),
    (('.com.au', '.au'), 'en-AU', 'AU'),
)


def _region(host):
    host = host.lower()
    for suffixes, hl, gl in REGIONS:
        if host.endswith(suffixes):
            return hl, gl
    return 'en-US', 'US'


def google_news_feed(url):
    """Return a Google News RSS search URL for the URL's host, or ``''``."""
    host = (urlsplit(url).hostname or '').lower()
    if not host or host.startswith('news.google.') or '.' not in host:
        return ''
    hl, gl = _region(host)
    lang = hl.split('-', maxsplit=1)[0]
    query = quote('site:%s' % host, safe='')
    return GOOGLE_NEWS.format(query=query, hl=hl, gl=gl, ceid='%s:%s' % (gl, lang))


def _client(fetcher):
    return fetcher if fetcher is not None else Fetcher(timeout=FETCH_TIMEOUT,
                                                       max_size=MAX_SIZE)


def discover_for_setup(url, fetcher=None, want_ai=None, suggest_fn=None):
    """Return ``{'feeds', 'fallback', 'ai', 'error'}`` for the setup page.

    ``fallback`` is a Google News feed for the domain, offered when the page is
    unreachable (bot challenge) or publishes no feed at all.
    """
    result = {'feeds': [], 'fallback': None, 'ai': None, 'error': None}
    client = _client(fetcher)
    try:
        refs = find_feeds(url, fetcher=client, verify=True, limit=LIMIT)
    except Exception as exc:  # noqa: BLE001 - discovery is advisory only
        result['error'] = ('%s: %s' % (type(exc).__name__, exc))[:200]
        refs = []
    result['feeds'] = [ref.as_dict() for ref in refs]
    if result['feeds']:
        return result

    fallback_url = google_news_feed(url)
    if fallback_url:
        result['fallback'] = {
            'url': fallback_url,
            'title': 'Google News: site:%s' % (urlsplit(url).hostname or ''),
            'reason': ('This page could not be fetched, so no feed could be read '
                       'from it (bot challenge, paywall or network error).'
                       if result['error'] else
                       'This site does not publish a feed.'),
        }

    use_ai = ai_config()['enabled'] if want_ai is None else bool(want_ai)
    if not use_ai:
        return result
    try:
        page = client.fetch(url)
        if page is not None and page.is_html:
            suggestion = (suggest_fn or suggest)(url, page.text)
            if suggestion:
                result['ai'] = suggestion.as_dict()
    except Exception:  # noqa: BLE001 - a hint must never break the page
        pass
    return result
