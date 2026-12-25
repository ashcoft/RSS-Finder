"""Feed discovery for the setup page.

The builder asks a user to pick elements from a page, which is the wrong first
step when the site already publishes a feed. Discovery runs before the builder:
it tries the same candidates the reader uses, and when the page is readable but
publishes nothing it can ask the configured model for hints.

Everything here is best effort: a slow or hostile site must never stop the
setup page from rendering.
"""

from __future__ import annotations

from pol.reader.ai_suggest import config as ai_config
from pol.reader.ai_suggest import suggest
from pol.reader.discover import find_feeds
from pol.reader.http import Fetcher

FETCH_TIMEOUT = 8
MAX_SIZE = 2 * 1024 * 1024
LIMIT = 5


def _client(fetcher):
    return fetcher if fetcher is not None else Fetcher(timeout=FETCH_TIMEOUT,
                                                       max_size=MAX_SIZE)


def discover_for_setup(url, fetcher=None, want_ai=None, suggest_fn=None):
    """Return ``{'feeds': [...], 'ai': {...} or None, 'error': str or None}``."""
    result = {'feeds': [], 'ai': None, 'error': None}
    client = _client(fetcher)
    try:
        refs = find_feeds(url, fetcher=client, verify=True, limit=LIMIT)
    except Exception as exc:  # noqa: BLE001 - discovery is advisory only
        result['error'] = ('%s: %s' % (type(exc).__name__, exc))[:200]
        refs = []
    result['feeds'] = [ref.as_dict() for ref in refs]
    if result['feeds']:
        return result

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
