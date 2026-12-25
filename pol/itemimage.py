"""Fill a feed item's missing image from the item's own page.

List pages often paint covers with JavaScript, so the image xpath a user picks
finds nothing even though every article page carries a social-card image. This
helper visits only the items that still lack an image, bounded in count and in
total time, and gives up quietly: a missing image must never cost an item.
"""

from __future__ import annotations

import os
import time

from .reader.parse import page_image

MAX_LOOKUPS = 12
TIMEOUT = 5
BUDGET = 20.0
_DISABLED = ('0', 'false', 'no', 'off')


def enabled():
    return os.environ.get('POL_FILL_ITEM_IMAGES', '1').strip().lower() not in _DISABLED


def _http_url(value):
    return isinstance(value, str) and value.lower().startswith(('http://', 'https://'))


def fill_item_images(items, fetcher=None, max_lookups=MAX_LOOKUPS, budget=BUDGET):
    """Set ``item['image']`` for items whose page advertises one.

    Items that already have an image, or whose link is not http(s), are left
    alone and never fetched. Failures are swallowed per item.
    """
    if not items or not enabled():
        return items

    pending = [item for item in items
               if not item.get('image') and _http_url(item.get('link'))]
    if not pending:
        return items

    if fetcher is None:
        from .reader.http import Fetcher
        fetcher = Fetcher(timeout=TIMEOUT, max_size=1024 * 1024)

    deadline = time.monotonic() + budget
    for item in pending[:max_lookups]:
        if time.monotonic() > deadline:
            break
        try:
            response = fetcher.fetch(item['link'], allow_meta=False)
        except Exception:  # noqa: BLE001 - gone, blocked, slow or malformed
            continue
        if not response or not response.ok or not response.is_html:
            continue
        try:
            image = page_image(response.text, getattr(response, 'url', item['link']))
        except Exception:  # noqa: BLE001
            continue
        if image:
            item['image'] = image
    return items
