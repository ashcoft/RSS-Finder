"""Feed discovery for the setup page.

The builder asks a user to pick elements from a page, which is the wrong first
step when the site already publishes a feed. Discovery runs before the builder:
it tries the same candidates the reader uses, and when nothing is found it
offers a Google News search for the domain and, if enabled, an AI hint.

Everything here is best effort and bounded by a wall-clock budget: a slow or
hostile site must never hold the setup page.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
import time
from urllib.parse import quote, urlsplit

# Django runs from /app/frontend, so the project root (which holds ``pol``) is not
# on sys.path at import time. Without this the module fails to import during
# ``manage.py check`` and the container crash-loops.
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from pol.reader.ai_suggest import config as ai_config  # noqa: E402
from pol.reader.ai_suggest import suggest  # noqa: E402
from pol.reader.discover import find_feeds, find_feeds_without_page  # noqa: E402
from pol.reader.errors import FetchError  # noqa: E402
from pol.reader.http import Fetcher  # noqa: E402

FETCH_TIMEOUT = 8
MAX_SIZE = 2 * 1024 * 1024
LIMIT = 5
BUDGET = float(os.environ.get('POL_DISCOVERY_BUDGET', '8'))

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
_PRIVATE_SUFFIX = re.compile(r'\.(local|internal|lan|home|corp|localdomain)$')


class _BudgetFetcher:
    """Fetcher proxy that spends a shared wall-clock budget.

    ``Fetcher`` timeouts are per socket operation, and discovery makes many
    requests, so a slow site could hold the view for minutes. Each call here
    gets at most the time left, and nothing is sent once the budget is gone.
    """

    def __init__(self, fetcher, deadline):
        self._fetcher = fetcher
        self._deadline = deadline

    def fetch(self, url, **kwargs):
        remaining = self._deadline - time.monotonic()
        if remaining < 0.5:
            raise FetchError('discovery budget exhausted', url=url)
        transport = getattr(self._fetcher, 'transport', None)
        if transport is not None and hasattr(transport, 'timeout'):
            transport.timeout = min(remaining, FETCH_TIMEOUT)
        return self._fetcher.fetch(url, **kwargs)


def _region(host):
    host = host.lower()
    for suffixes, hl, gl in REGIONS:
        if host.endswith(suffixes):
            return hl, gl
    return 'en-US', 'US'


def _public_host(url):
    """Return the searchable host (no ``www.``, no trailing dot) or ``''``."""
    host = (urlsplit(url).hostname or '').strip('.').lower()
    if not host or '.' not in host or host.startswith('news.google.'):
        return ''
    if _PRIVATE_SUFFIX.search(host):
        return ''
    if _is_private_ip(host):
        return ''
    return host[4:] if host.startswith('www.') else host


def _is_private_ip(host):
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def google_news_feed(url):
    """Return a Google News RSS search URL for the URL's domain, or ``''``."""
    host = _public_host(url)
    if not host:
        return ''
    hl, gl = _region(host)
    lang = hl.split('-', maxsplit=1)[0]
    query = quote('site:%s' % host, safe='')
    return GOOGLE_NEWS.format(query=query, hl=hl, gl=gl, ceid='%s:%s' % (gl, lang))


def hosted_fallback(fallback, base_url=''):
    """Serve the Google News fallback through this app's reader.

    Google's search feed carries no image at all. The reader fills one from each
    item's own page (``pol.itemimage``), so the URL worth subscribing to is the
    one served here, not the raw news.google.com one.
    """
    if not fallback or not fallback.get('url'):
        return fallback
    hosted = dict(fallback)
    hosted['source_url'] = fallback['url']
    hosted['url'] = '%s/read?url=%s' % (
        (base_url or '').rstrip('/'), quote(fallback['url'], safe=''))
    return hosted


def _client(fetcher):
    return fetcher if fetcher is not None else Fetcher(timeout=FETCH_TIMEOUT,
                                                       max_size=MAX_SIZE)


def _feeds(url, client):
    """Return ``(refs, blocked)``: feeds found, and whether the page failed."""
    try:
        return find_feeds(url, fetcher=client, verify=True, limit=LIMIT), False
    except Exception:  # noqa: BLE001 - the page may be blocked or broken
        return _feeds_by_probe(url, client), True


def _feeds_by_probe(url, client):
    try:
        return find_feeds_without_page(url, fetcher=client, limit=LIMIT)
    except Exception:  # noqa: BLE001
        return []


def _ai_hint(url, client, suggest_fn):
    """Ask the model for hints, only for a page that actually answered 2xx."""
    try:
        page = client.fetch(url)
    except Exception:  # noqa: BLE001 - unreachable or over budget
        return None
    if not page or not page.ok or not page.is_html:
        return None
    suggestion = (suggest_fn or suggest)(url, page.text)
    return suggestion.as_dict() if suggestion else None


def discover_for_setup(url, fetcher=None, want_ai=None, suggest_fn=None):
    """Return ``{'feeds', 'fallback', 'ai'}`` for the setup page.

    ``fallback`` is a Google News feed for the domain, offered when the page is
    unreachable (bot challenge) or publishes no feed at all.
    """
    result = {'feeds': [], 'fallback': None, 'ai': None}
    client = _BudgetFetcher(_client(fetcher), time.monotonic() + BUDGET)

    refs, blocked = _feeds(url, client)
    result['feeds'] = [ref.as_dict() for ref in refs]
    if result['feeds']:
        return result

    host = _public_host(url)
    fallback_url = google_news_feed(url)
    if fallback_url:
        result['fallback'] = {
            'url': fallback_url,
            'title': 'Google News: site:%s' % host,
            'reason': ('This page could not be read (bot challenge, paywall or '
                       'network error) and no feed was found.'
                       if blocked else
                       'This site does not publish a feed.'),
        }

    use_ai = ai_config()['enabled'] if want_ai is None else bool(want_ai)
    if use_ai:
        result['ai'] = _ai_hint(url, client, suggest_fn)
    return result
