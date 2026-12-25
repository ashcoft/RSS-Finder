"""Optional AI help for feed discovery.

The deterministic discovery in :mod:`pol.reader.discover` already tries the
``<link rel="alternate">`` tags, feed-looking anchors and the well-known paths.
This module covers the remaining case: the page is readable, discovery found
nothing, and the user still wants a starting point. It asks a chat model for the
most likely feed URLs and, when the site publishes none, where the article list
lives so the builder can offer hints.

Nothing here may break a page render. Every failure path returns ``None``.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

MAX_EXCERPT = 12000
DEFAULT_TIMEOUT = 20
MAX_FEEDS = 5

SYSTEM_PROMPT = (
    'You locate RSS or Atom feeds for a web page. Reply with JSON only: '
    '{"feeds": [{"url": "...", "title": "..."}], "selectors": {}, '
    '"explanation": "..."}. '
    'feeds holds absolute http(s) feed URLs you are confident about, at most five. '
    'If no feed exists, leave feeds empty and use selectors to describe the '
    'article list as XPath 1.0 expressions (the editor evaluates XPath), for '
    'example {"item": "//div[@class=\'story\']", "link": ".//h2/a/@href", '
    '"title": ".//h2/a/text()"}. '
    'Never invent a URL. Keep explanation under 200 characters.'
)


@dataclass
class Suggestion:
    """What the model proposed: candidate feeds and optional selector hints."""

    feeds: list = field(default_factory=list)
    selectors: dict = field(default_factory=dict)
    explanation: str = ''

    def as_dict(self):
        # selectors travel as a list of {name, value}: a dict key called
        # "items" would shadow dict.items() in a Django template loop.
        return {
            'feeds': list(self.feeds),
            'selectors': [{'name': name, 'value': value}
                          for name, value in self.selectors.items()],
            'explanation': self.explanation,
        }


def config(environ=None):
    """Read the endpoint from the environment; disabled unless fully configured."""
    environ = environ if environ is not None else os.environ
    base_url = (environ.get('AI_FEED_BASE_URL') or '').strip().rstrip('/')
    model = (environ.get('AI_FEED_MODEL') or '').strip()
    api_key = (environ.get('AI_FEED_API_KEY') or '').strip()
    try:
        timeout = int(environ.get('AI_FEED_TIMEOUT') or DEFAULT_TIMEOUT)
    except ValueError:
        timeout = DEFAULT_TIMEOUT
    return {
        'base_url': base_url,
        'model': model,
        'api_key': api_key,
        'timeout': max(5, timeout),
        'enabled': bool(base_url and model),
    }


def enabled(environ=None):
    return config(environ)['enabled']


KEPT_ATTRS = ('class', 'id', 'rel', 'type', 'property', 'name', 'href', 'src')


def _safe_tag(match):
    """Rebuild one tag with structural attributes only, values from URLs trimmed."""
    tag = match.group(0)
    name = match.group(1).lower()
    if name in ('script', 'style', 'noscript', 'template', 'input', 'form'):
        return ''
    kept = []
    for attr in re.finditer(r'([a-zA-Z-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')', tag):
        key = attr.group(1).lower()
        if key not in KEPT_ATTRS:
            continue
        value = attr.group(3) if attr.group(3) is not None else attr.group(4)
        if key in ('href', 'src'):
            value = value.split('?', 1)[0].split('#', 1)[0]
        kept.append('%s="%s"' % (key, value[:120]))
    return '<%s %s>' % (name, ' '.join(kept)) if kept else '<%s>' % name


def structure_excerpt(html_text, limit=MAX_EXCERPT):
    """Keep the tag skeleton and short labels; drop bodies, prose and values.

    Attribute values are a leak channel (hidden inputs, signed URLs, tokens), so
    only the structural attributes in ``KEPT_ATTRS`` survive, with query strings
    and fragments stripped.
    """
    if not html_text:
        return ''
    text = re.sub(r'(?is)<(script|style|noscript|template)\b[^>]*>.*?</\1>', ' ', html_text)
    text = re.sub(r'(?s)<!--.*?-->', ' ', text)
    text = re.sub(r'<\s*([a-zA-Z0-9]+)((?:\s+[^<>]*)?)\s*/?>', _safe_tag, text)
    text = re.sub(r'(?s)>[^<]{40,}<', '><', text)
    text = re.sub(r'\s+', ' ', text)
    return text[:limit]


def _post_json(url, payload, api_key='', timeout=DEFAULT_TIMEOUT):
    """POST JSON and return the decoded response. Raises on any failure."""
    if not url.lower().startswith(('http://', 'https://')):
        raise ValueError('AI_FEED_BASE_URL must be http(s)')
    data = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(url, data=data, method='POST')
    request.add_header('Content-Type', 'application/json')
    request.add_header('Accept', 'application/json')
    if api_key:
        request.add_header('Authorization', 'Bearer ' + api_key)
    # An explicit opener instead of urlopen(): the scheme is validated above and
    # only http(s) handlers are installed, so file:/ and custom schemes cannot be
    # reached even if the configured base URL changes.
    opener = urllib.request.build_opener(urllib.request.HTTPHandler,
                                         urllib.request.HTTPSHandler)
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8', 'replace'))


def public_url(url):
    """The URL without userinfo, query or fragment (they can carry secrets)."""
    parts = urlsplit(url)
    host = parts.hostname or ''
    netloc = host if not parts.port else '%s:%d' % (host, parts.port)
    return urlunsplit((parts.scheme, netloc, parts.path, '', ''))


def _extract_json(content):
    """Pull a JSON object out of a model reply, tolerating code fences."""
    if not isinstance(content, str):
        return None
    text = content.strip()
    text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.S)
    start = text.find('{')
    end = text.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except ValueError:
        return None


def _clean_feeds(raw, limit=MAX_FEEDS):
    feeds = []
    seen = set()
    for entry in raw or []:
        if isinstance(entry, str):
            entry = {'url': entry}
        if not isinstance(entry, dict):
            continue
        url = str(entry.get('url') or '').strip()
        if not url.lower().startswith(('http://', 'https://')) or url in seen:
            continue
        seen.add(url)
        feeds.append({'url': url, 'title': str(entry.get('title') or '').strip()[:120]})
        if len(feeds) >= limit:
            break
    return feeds


def _clean_selectors(raw):
    if not isinstance(raw, dict):
        return {}
    cleaned = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, str) and value.strip():
            cleaned[key[:32]] = value.strip()[:200]
        if len(cleaned) >= 12:
            break
    return cleaned


def suggest(url, html_text, config_override=None, post=None):
    """Ask the configured model for feed hints. Returns ``Suggestion`` or ``None``."""
    settings = config_override if config_override is not None else config()
    if not settings.get('enabled'):
        return None
    excerpt = structure_excerpt(html_text)
    if not excerpt:
        return None
    payload = {
        'model': settings['model'],
        'temperature': 0,
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': 'Page: %s\n\nHTML structure:\n%s'
                                         % (public_url(url), excerpt)},
        ],
    }
    poster = post or _post_json
    try:
        response = poster(settings['base_url'] + '/chat/completions', payload,
                          settings.get('api_key', ''), settings['timeout'])
    except Exception:  # noqa: BLE001 - a hint must never break the page
        return None
    try:
        content = response['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError):
        return None
    data = _extract_json(content)
    if not data:
        return None
    feeds = _clean_feeds(data.get('feeds'))
    selectors = _clean_selectors(data.get('selectors'))
    explanation = str(data.get('explanation') or '').strip()[:200]
    if not feeds and not selectors:
        return None
    return Suggestion(feeds=feeds, selectors=selectors, explanation=explanation)
