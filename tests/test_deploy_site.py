import os
import unittest
from unittest import mock

from tests import support
import deploy_site

with open(os.path.join(support.ROOT, 'site', 'index.html')) as f:
    TEMPLATE = f.read()

RED_CAMP = {
    'title': 'Red Camp Temperature',
    'description': 'Live photo & timelapse at Red Camp.',
    'url': 'https://redcamp.example',
    'image': 'https://redcamp.example/latest_pic.jpg',
    'timezone': 'America/New_York',
    'header_html': '<div class="media" style="padding-top:75%"><iframe src="https://x.example/clip"></iframe></div>',
}


class RenderSiteTest(unittest.TestCase):
    def test_full_site_config(self):
        support.reset_config(site=RED_CAMP)
        page = deploy_site.renderSite(TEMPLATE)
        self.assertNotRegex(page, r'\{\{\w+\}\}')
        self.assertIn('<title>Red Camp Temperature</title>', page)
        self.assertIn('content="Live photo &amp; timelapse at Red Camp."', page)
        self.assertIn('<meta property="og:image" content="https://redcamp.example/latest_pic.jpg">', page)
        self.assertIn('summary_large_image', page)
        self.assertIn(RED_CAMP['header_html'], page)   # inserted as is
        self.assertIn('const TZ = "America/New_York";', page)

    def test_minimal_config_uses_defaults_and_omits_previews(self):
        support.reset_config(site_display_name='Camp')
        with mock.patch.object(deploy_site, 'systemTimezone', return_value='America/Chicago'):
            page = deploy_site.renderSite(TEMPLATE)
        self.assertNotRegex(page, r'\{\{\w+\}\}')
        self.assertIn('<title>Camp Temperature</title>', page)
        self.assertNotIn('og:', page)
        self.assertNotIn('name="description"', page)
        self.assertIn('const TZ = "America/Chicago";', page)

    def test_title_is_escaped(self):
        support.reset_config(site={'title': 'A <b> & B'})
        self.assertIn('<title>A &lt;b&gt; &amp; B</title>', deploy_site.renderSite(TEMPLATE))

    def test_unknown_placeholder_fails_loudly(self):
        support.reset_config()
        with self.assertRaises(KeyError):
            deploy_site.renderSite('{{nope}}')


if __name__ == '__main__':
    unittest.main()
