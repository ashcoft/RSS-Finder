"""Give a feed item the image its own page advertises.

List pages often paint covers with JavaScript, so the image xpath a user picks
finds nothing even though every article carries a social-card image.

This runs inside the feed build, which happens on the Twisted reactor thread, so
it must never wait for the network: results come from a small cache, and misses
are queued on a bounded worker pool for the next request. The first request of a
fresh feed therefore has no image yet; the reader's next poll does. That mirrors
the existing ``_image_lengths`` behaviour in ``pol/feed.py``.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .reader.parse import safe_page_image

TTL = 6 * 3600
_ALLOW_PRIVATE = None       # the reader's SSRF policy, adopted via configure()
MAX_CACHED = 500          # anonymous callers must not grow this without bound
MAX_INFLIGHT = 4
WORKERS = 2
TIMEOUT = 5
DISABLED_VALUES = ('0', 'false', 'no', 'off')

_CACHE = {}
_INFLIGHT = set()
_LOCK = threading.Lock()
_EXECUTOR = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix='itemimage')


def enabled():
    """Whether item image lookups are allowed (``POL_FILL_ITEM_IMAGES=0`` off)."""
    return os.environ.get('POL_FILL_ITEM_IMAGES', '1').strip().lower() not in DISABLED_VALUES


def _http_url(value):
    return isinstance(value, str) and value.lower().startswith(('http://', 'https://'))


def configure(allow_private=None):
    """Adopt the caller's SSRF policy for the queued lookups.

    Without it the worker falls back to the environment default, which would let
    an anonymous read reach internal hosts when ``POL_READER_ALLOW_PRIVATE`` is
    on for a trusted deployment.
    """
    global _ALLOW_PRIVATE
    _ALLOW_PRIVATE = allow_private


def _user_agent():
    try:
        from settings import DOWNLOADER_USER_AGENT
        return DOWNLOADER_USER_AGENT
    except Exception:  # noqa: BLE001 - settings is optional outside the app
        return 'Mozilla/5.0 (compatible; RSS Finder)'


def _lookup(url):
    """Fetch one page and remember its image (runs on the worker pool)."""
    image = ''
    try:
        from .reader.http import Fetcher
        fetcher = Fetcher(timeout=TIMEOUT, max_size=1024 * 1024,
                          user_agent=_user_agent(),
                          allow_private=_ALLOW_PRIVATE)
        response = fetcher.fetch(url, allow_meta=False)
        if response and response.ok and response.is_html:
            image = safe_page_image(response.text, getattr(response, 'url', url))
    except Exception:  # noqa: BLE001 - gone, blocked, slow or unparsable
        image = ''
    with _LOCK:
        _INFLIGHT.discard(url)
        if image:
            _CACHE[url] = (image, time.monotonic() + TTL)
            _prune()


def _prune():
    """Drop expired entries, then the oldest, so the cache stays bounded."""
    if len(_CACHE) <= MAX_CACHED:
        return
    now = time.monotonic()
    for key in [k for k, (_, deadline) in _CACHE.items() if deadline <= now]:
        del _CACHE[key]
    while len(_CACHE) > MAX_CACHED:
        del _CACHE[min(_CACHE, key=lambda k: _CACHE[k][1])]


def _cached(url):
    with _LOCK:
        entry = _CACHE.get(url)
        if entry and entry[1] > time.monotonic():
            return entry[0]
    return ''


def _queued(url):
    with _LOCK:
        if url in _INFLIGHT or len(_INFLIGHT) >= MAX_INFLIGHT:
            return False
        _INFLIGHT.add(url)
    _EXECUTOR.submit(_lookup, url)
    return True


def fill_item_images(items, max_lookups=12, allow_queue=True):
    """Set ``item['image']`` where it is known, and queue the rest.

    Never blocks. Items that already have an image, or whose link is not
    http(s), are ignored. With ``allow_queue=False`` only cached images are
    attached, which is what an offline read or a preview needs.
    """
    if not items or not enabled():
        return items
    queued = 0
    for item in items:
        if item.get('image') or not _http_url(item.get('link')):
            continue
        image = _cached(item['link'])
        if image:
            item['image'] = image
        elif allow_queue and queued < max_lookups and _queued(item['link']):
            queued += 1
    return items


def clear_cache():
    """Drop cached lookups (tests and the CLI)."""
    with _LOCK:
        _CACHE.clear()
        _INFLIGHT.clear()
