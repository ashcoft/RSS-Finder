"""The footer credits the running code and links back to the source repository."""

import os

import django
from django.test import Client, override_settings

from tests.captcha_utils import captcha_data

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'frontend.frontend.settings')
django.setup()

TEST_SETTINGS = dict(ROOT_URLCONF='frontend.frontend.urls', ALLOWED_HOSTS=['testserver'], CAP_TEST_MODE=True)

SOURCE_URL = 'https://github.com/ashcoft/rss-finder'


@override_settings(**TEST_SETTINGS)
def test_footer_links_to_the_source_repository():
    response = Client().get('/en/', captcha_data())
    assert response.status_code == 200

    html = response.content.decode()
    assert SOURCE_URL in html

    # The link opens in a new tab and cannot reach back through window.opener.
    start = html.index(SOURCE_URL)
    anchor = html[html.rindex('<a', 0, start):html.index('>', start)]
    assert 'target="_blank"' in anchor
    assert 'rel="noopener noreferrer"' in anchor
