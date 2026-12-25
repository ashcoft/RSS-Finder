"""Tests for the optional AI feed suggestion helper (no network)."""

import json

from pol.reader import ai_suggest

ENABLED = {
    'AI_FEED_BASE_URL': 'https://router.example/v1',
    'AI_FEED_MODEL': 'test-model',
    'AI_FEED_API_KEY': 'secret',
}


def test_disabled_without_configuration():
    assert ai_suggest.config({})['enabled'] is False
    assert ai_suggest.suggest('https://example.com/', '<html></html>', config_override={}) is None


def test_enabled_with_base_url_and_model():
    cfg = ai_suggest.config(ENABLED)
    assert cfg['enabled'] is True
    assert cfg['base_url'] == 'https://router.example/v1'


def test_structure_excerpt_drops_scripts_and_prose():
    html = ('<html><head><script>var x = "ignore me";</script></head>'
            '<body><div class="story"><h2><a href="/a">Short title</a></h2>'
            + 'x' * 500 + '</div></body></html>')
    excerpt = ai_suggest.structure_excerpt(html)
    assert 'ignore me' not in excerpt
    assert 'href="/a"' in excerpt
    assert len(excerpt) < len(html)


def test_suggest_parses_fenced_json_and_filters_bad_urls():
    reply = {
        'choices': [{'message': {'content': '```json\n' + json.dumps({
            'feeds': [{'url': 'https://example.com/feed', 'title': 'Feed'},
                      {'url': 'ftp://example.com/feed'},
                      {'url': 'javascript:alert(1)'}],
            'selectors': {'item': 'div.story', 'link': 'h2 a'},
            'explanation': 'No feed; use the story list.',
        }) + '\n```'}}]
    }
    calls = []

    def post(url, payload, api_key='', timeout=0):
        calls.append((url, payload, api_key))
        return reply

    suggestion = ai_suggest.suggest('https://example.com/', '<html></html>',
                                    config_override=ai_suggest.config(ENABLED), post=post)
    assert suggestion is not None
    assert suggestion.feeds == [{'url': 'https://example.com/feed', 'title': 'Feed'}]
    assert suggestion.selectors['item'] == 'div.story'
    assert calls[0][0] == 'https://router.example/v1/chat/completions'
    assert calls[0][2] == 'secret'
    assert calls[0][1]['model'] == 'test-model'


def test_suggest_returns_none_when_the_call_fails():
    def boom(*args, **kwargs):
        raise TimeoutError('route is down')

    assert ai_suggest.suggest('https://example.com/', '<html></html>',
                             config_override=ai_suggest.config(ENABLED), post=boom) is None


def test_suggest_returns_none_on_unusable_reply():
    def post(*args, **kwargs):
        return {'choices': [{'message': {'content': 'no json here'}}]}

    assert ai_suggest.suggest('https://example.com/', '<html></html>',
                             config_override=ai_suggest.config(ENABLED), post=post) is None


def test_suggest_ignores_empty_result():
    def post(*args, **kwargs):
        return {'choices': [{'message': {'content': json.dumps({'feeds': [], 'selectors': {}})}}]}

    assert ai_suggest.suggest('https://example.com/', '<html></html>',
                             config_override=ai_suggest.config(ENABLED), post=post) is None


def test_as_dict_returns_selectors_as_pairs():
    suggestion = ai_suggest.Suggestion(feeds=[{'url': 'https://x/feed', 'title': 'F'}],
                                       selectors={'items': '//div', 'link': './/a/@href'},
                                       explanation='hint')
    data = suggestion.as_dict()
    assert data['selectors'] == [{'name': 'items', 'value': '//div'},
                                 {'name': 'link', 'value': './/a/@href'}]
    assert data['feeds'][0]['url'] == 'https://x/feed'


def test_public_url_drops_credentials_and_query():
    assert ai_suggest.public_url('https://u:p@example.com/a/b?token=secret#frag') \
        == 'https://example.com/a/b'
    assert ai_suggest.public_url('https://example.com/') == 'https://example.com/'


def test_structure_excerpt_drops_hidden_inputs_and_attribute_values():
    html = ('<html><body><form><input type="hidden" name="csrf" value="tok123">'
            '</form><div class="card" data-token="secret" style="color:red">'
            '<a href="/p/1?token=abc">Title</a></div></body></html>')
    excerpt = ai_suggest.structure_excerpt(html)
    assert 'tok123' not in excerpt
    assert 'secret' not in excerpt
    assert 'token=abc' not in excerpt
    assert '<input' not in excerpt and '<form' not in excerpt
    assert 'class="card"' in excerpt and 'href="/p/1"' in excerpt
