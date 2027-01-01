from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from vendors import gigabyte


HTML = (Path(__file__).parent / 'fixtures/gigabyte_bios_rows.html').read_text(encoding='utf-8')
URL = 'https://www.gigabyte.com/Motherboard/example/support#dl'


class GigabyteFetchingTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {
            'GIGABYTE_FORCE_HEADFUL': '0', 'GIGABYTE_HTTP_FIRST': '1',
            'GIGABYTE_HEADFUL_ATTEMPTS': '2', 'GIGABYTE_BATCH_TRY_HEADLESS': '1',
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def fetch(self, **kwargs):
        return gigabyte._latest_two_with_fetchers('Example', URL, **kwargs)

    def test_complete_http_response_does_not_open_browser(self):
        headless, headful = MagicMock(), MagicMock()
        result = self.fetch(fetch_http=lambda url: HTML, fetch_headless=headless, fetch_headful=headful)
        self.assertTrue(result['ok'])
        self.assertEqual(result['fetch_mode'], 'http')
        self.assertEqual(result['fetch_attempts'], 1)
        self.assertGreaterEqual(result['fetch_seconds'], 0)
        self.assertEqual(result['versions'][1]['version'], 'F12E')
        headless.assert_not_called()
        headful.assert_not_called()

    def test_blocked_http_response_falls_back_to_browser(self):
        result = self.fetch(fetch_http=lambda url: '<h1>Access Denied</h1>', fetch_headless=lambda url: HTML)
        self.assertTrue(result['ok'])
        self.assertEqual(result['fetch_mode'], 'headless')
        self.assertEqual(result['fetch_attempts'], 2)

    def test_incomplete_http_list_is_not_mistaken_for_latest_two(self):
        with patch.object(gigabyte, '_parse_versions', side_effect=[
            [{'version': 'F1', 'date': '2024-01-01'}],
            [{'version': 'F12', 'date': '2026-12-07'}, {'version': 'F12E', 'date': '2026-10-19'}],
        ]):
            result = self.fetch(fetch_http=lambda url: 'incomplete', fetch_headless=lambda url: HTML)
        self.assertEqual(result['fetch_mode'], 'headless')
        self.assertEqual(result['versions'][0]['version'], 'F12')

    def test_http_exception_still_allows_headed_fallback(self):
        result = self.fetch(fetch_http=MagicMock(side_effect=TimeoutError('timeout')),
                            fetch_headless=MagicMock(side_effect=RuntimeError('blocked')),
                            fetch_headful=lambda url: HTML)
        self.assertTrue(result['ok'])
        self.assertEqual(result['fetch_mode'], 'headful')
        self.assertEqual(result['fetch_attempts'], 3)

    def test_permanent_headed_http_error_is_not_retried(self):
        headed = MagicMock(side_effect=RuntimeError('http:403 Gigabyte support request failed'))
        with patch.object(gigabyte.time, 'sleep') as sleep:
            result = self.fetch(fetch_headful=headed)
        self.assertFalse(result['ok'])
        self.assertIn('http:403', result['error'])
        self.assertEqual(result['fetch_attempts'], 1)
        headed.assert_called_once_with(URL)
        sleep.assert_not_called()

    def test_transient_headed_error_is_retried(self):
        headed = MagicMock(side_effect=[TimeoutError('timeout'), HTML])
        with patch.object(gigabyte.time, 'sleep') as sleep:
            result = self.fetch(fetch_headful=headed)
        self.assertTrue(result['ok'])
        self.assertEqual(result['fetch_attempts'], 2)
        sleep.assert_called_once_with(1.0)

    def test_force_headed_preserves_existing_override(self):
        http, headless = MagicMock(), MagicMock()
        with patch.dict('os.environ', {'GIGABYTE_FORCE_HEADFUL': '1'}):
            result = self.fetch(fetch_http=http, fetch_headless=headless, fetch_headful=lambda url: HTML)
        self.assertEqual(result['fetch_mode'], 'headful')
        http.assert_not_called()
        headless.assert_not_called()

    def test_http_requests_have_bounded_timeouts_and_raise_status_errors(self):
        session = MagicMock()
        session.get.return_value.text = HTML
        with patch.object(gigabyte, '_save_html_if_requested'):
            self.assertEqual(gigabyte._fetch_with_http(session, URL), HTML)
        session.get.assert_called_once_with(URL, timeout=(5, 12))
        session.get.return_value.raise_for_status.assert_called_once()

    def test_ready_browser_page_returns_without_fixed_waits_or_tab_clicks(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.return_value = HTML
        with patch.object(gigabyte, '_save_html_if_requested'):
            self.assertEqual(gigabyte._fetch_with_page(page, URL), HTML)
        self.assertEqual(page.goto.call_args.kwargs['wait_until'], 'commit')
        page.wait_for_timeout.assert_not_called()
        page.wait_for_selector.assert_not_called()
        page.locator.assert_not_called()

    def test_loading_page_waits_for_release_fields_then_returns(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.side_effect = ['<html>Loading</html>', HTML]
        with patch.object(gigabyte, '_save_html_if_requested'):
            self.assertEqual(gigabyte._fetch_with_page(page, URL), HTML)
        page.wait_for_selector.assert_called_once()
        page.locator.assert_not_called()

    def test_browser_http_failure_does_not_wait_for_selectors(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=403)
        with patch.object(gigabyte, '_save_html_if_requested'):
            with self.assertRaisesRegex(RuntimeError, 'http:403'):
                gigabyte._fetch_with_page(page, URL)
        page.wait_for_selector.assert_not_called()
        page.locator.assert_not_called()

    def test_batch_http_success_never_starts_playwright(self):
        with patch.object(gigabyte, '_http_session'), \
                patch.object(gigabyte, '_fetch_with_http', return_value=HTML), \
                patch.object(gigabyte, 'sync_playwright') as playwright:
            results = gigabyte.latest_many([{'model': 'One', 'url': URL}, {'model': 'Two', 'url': URL}])
        self.assertEqual([r['fetch_mode'] for r in results], ['http', 'http'])
        playwright.assert_not_called()

    def test_batch_reuses_and_closes_browser_only_when_needed(self):
        context, browser, page = MagicMock(), MagicMock(), MagicMock()
        with patch.object(gigabyte, '_http_session'), \
                patch.object(gigabyte, '_fetch_with_http', side_effect=RuntimeError('http:403')), \
                patch.object(gigabyte, 'sync_playwright') as playwright, \
                patch.object(gigabyte, '_open_context', return_value=(context, browser, page)) as open_context, \
                patch.object(gigabyte, '_fetch_with_fresh_page', return_value=HTML):
            results = gigabyte.latest_many([{'model': 'One', 'url': URL}, {'model': 'Two', 'url': URL}])
        self.assertTrue(all(r['ok'] for r in results))
        playwright.assert_called_once()
        open_context.assert_called_once()
        context.close.assert_called_once()
        browser.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
