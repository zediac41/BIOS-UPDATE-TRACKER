from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from vendors import msi


# Matches MSI's current BaseSpecTable.js desktop/mobile structure.
DESKTOP = """
<table class="specTable">
  <caption class="sr-only">AMI BIOS</caption>
  <thead><tr><th>Title</th><th>Version</th><th>Release Date</th><th>File Size</th></tr></thead>
  <tbody><tr><td>AMI BIOS</td><td>7D75v1R3</td><td>2026-09-09</td><td>18 MB</td><td>Download</td></tr></tbody>
</table>
<table class="specTable">
  <caption class="sr-only">AMI BIOS</caption>
  <tbody><tr><td>AMI BIOS</td><td>7D75v1R4 <em>(Beta version)</em></td><td>2026-12-07</td><td>18 MB</td><td>Download</td></tr></tbody>
</table>
"""
MOBILE = """
<table class="specTable specTable--mobile"><caption>AMI BIOS</caption><tbody>
  <tr><th scope="row">Title</th><td>AMI BIOS</td></tr>
  <tr><th scope="row">Version</th><td>7D75v1R4(Beta version)</td></tr>
  <tr><th scope="row">Release Date</th><td>2026/12/07</td></tr>
  <tr><th scope="row">File Size</th><td>18 MB</td></tr>
</tbody></table>
"""
LEGACY = """
<section class="spec"><span>Title</span><span>Version</span>
<span>Release Date</span><span>File Size</span>
<div class="download"><span class="icon-msi-download2"></span>Download</div>
<span>AMI BIOS</span><span>7E25v1C (Beta)</span><span>2026-08-25</span><span>10 MB</span>
</section>
"""
DENIED = '<html><title>Access Denied</title><h1>Access Denied</h1><p>You do not have permission to access this server.</p></html>'
URL = "https://www.msi.com/Motherboard/MAG-B650-TOMAHAWK-WIFI/support#bios"


class MsiParsingTests(unittest.TestCase):
    def test_current_desktop_tables_include_beta_and_sort_latest_first(self):
        with patch.object(msi, "_save_debug_html", create=True):
            result = msi._result_from_html("MAG B650 TOMAHAWK WIFI", URL, DESKTOP)
        self.assertTrue(result["ok"])
        self.assertEqual(result["versions"], [
            {"version": "7D75v1R4", "date": "2026-12-07"},
            {"version": "7D75v1R3", "date": "2026-09-09"},
        ])

    def test_current_mobile_table_and_duplicate_variants(self):
        rows = msi._parse_bios_rows(MOBILE + MOBILE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["version"], "7D75v1R4")
        self.assertEqual(rows[0]["date"], "2026-12-07")

    def test_legacy_span_layout_still_works(self):
        rows = msi._parse_bios_rows(LEGACY)
        self.assertEqual([(r["version"], r["date"]) for r in rows], [("7E25v1C", "2026-08-25")])

    def test_non_bios_tables_and_incomplete_rows_are_not_bios_results(self):
        html = DESKTOP.replace("AMI BIOS", "Chipset Driver")
        self.assertEqual(msi._parse_bios_rows(html), [])
        self.assertEqual(msi._parse_bios_rows(DESKTOP.replace("2026-09-09", "").replace("2026-12-07", "")), [])
        self.assertEqual(msi._parse_bios_rows("<body>BIOS 7D75v1R4 updated 2026-12-07</body>"), [])

    def test_mixed_desktop_and_mobile_variants_are_deduplicated(self):
        self.assertEqual(len(msi._parse_bios_rows(DESKTOP + MOBILE)), 2)

    def test_empty_data_cell_is_not_replaced_by_a_caption_or_download_timestamp(self):
        html = DESKTOP.replace("2026-09-09", "").replace("2026-12-07", "")
        html += '<time datetime="2026-12-09">2026-12-09</time>'
        self.assertEqual(msi._parse_bios_rows(html), [])


class MsiFetchingTests(unittest.TestCase):
    def setUp(self):
        sleep = patch.object(msi.time, 'sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def test_pacer_spaces_requests_without_delaying_the_first_request(self):
        with patch.dict('os.environ', {'MSI_REQUEST_INTERVAL_SECONDS': '2'}), \
                patch.object(msi.time, 'monotonic', side_effect=[100.0, 100.0, 100.5, 102.0]):
            wait = msi._request_pacer()
            wait()
            self.sleep.assert_not_called()
            wait()
        self.sleep.assert_called_once_with(1.5)

    def test_pacer_does_not_add_a_wait_after_a_slow_request(self):
        with patch.dict('os.environ', {'MSI_REQUEST_INTERVAL_SECONDS': '2'}), \
                patch.object(msi.time, 'monotonic', side_effect=[100.0, 100.0, 105.0, 105.0]):
            wait = msi._request_pacer()
            wait()
            wait()
        self.sleep.assert_not_called()

    def test_denied_pages_are_rejected_and_get_an_explicit_error(self):
        self.assertTrue(msi._is_unusable_page(DENIED))
        with patch.object(msi, "_save_debug_html"):
            result = msi._result_from_html("Test", URL, DENIED)
        self.assertFalse(result["ok"])
        self.assertIn("403", result["error"])
        self.assertEqual(result["versions"], [])

    def test_http_errors_do_not_wait_for_cookie_banner_or_bios_elements(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=403)
        with self.assertRaisesRegex(RuntimeError, "http:403"):
            msi._load_once(page, URL)
        page.wait_for_selector.assert_not_called()
        page.get_by_text.assert_not_called()

    def test_denied_page_with_http_200_is_still_an_error(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.return_value = DENIED
        with self.assertRaisesRegex(RuntimeError, "access denied"):
            msi._load_once(page, URL)
        page.wait_for_selector.assert_not_called()

    def test_ready_page_returns_without_tab_clicks_or_missing_element_waits(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.return_value = DESKTOP
        msi._load_once(page, URL)
        self.assertEqual(page.goto.call_args.kwargs['wait_until'], 'commit')
        page.wait_for_selector.assert_not_called()
        page.locator.assert_not_called()
        page.get_by_text.assert_not_called()
        page.wait_for_timeout.assert_not_called()

    def test_loading_page_returns_when_bios_rows_arrive(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.side_effect = ['<body>Loading</body>', DESKTOP]
        msi._load_once(page, URL)
        page.wait_for_selector.assert_called_once()
        self.assertEqual(page.wait_for_selector.call_args.kwargs['state'], 'attached')
        page.locator.assert_not_called()

    def test_selected_bios_tab_is_not_reloaded(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.side_effect = ['<body>Loading</body>', '<body>Loading</body>', DESKTOP]
        page.locator.return_value.is_visible.return_value = False
        tab = page.get_by_role.return_value.first
        tab.is_visible.return_value = True
        tab.get_attribute.return_value = 'true'
        msi._load_once(page, URL)
        tab.click.assert_not_called()
        page.get_by_text.return_value.first.click.assert_not_called()

    def test_inactive_bios_tab_is_clicked_when_visible(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.side_effect = ['<body>Loading</body>', '<body>Loading</body>', DESKTOP]
        page.locator.return_value.is_visible.return_value = False
        tab = page.get_by_role.return_value.first
        tab.is_visible.return_value = True
        tab.get_attribute.return_value = 'false'
        msi._load_once(page, URL)
        tab.click.assert_called_once_with(timeout=1000)

    def test_mobile_duplicates_are_not_mistaken_for_two_releases(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.side_effect = [MOBILE + MOBILE, DESKTOP]
        msi._load_once(page, URL)
        page.wait_for_selector.assert_called_once()

    def test_single_real_release_is_still_supported_after_readiness_wait(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.return_value = MOBILE
        page.locator.return_value.nth.return_value.wait_for.side_effect = msi.PlaywrightTimeoutError('one release')
        with patch.object(msi, '_save_debug_html'):
            html = msi._fetch_html_with_page(page, URL)
        self.assertEqual(len(msi._parse_bios_rows(html)), 1)

    def test_driver_table_is_not_a_ready_bios_page(self):
        page = MagicMock()
        page.goto.return_value = SimpleNamespace(status=200)
        page.content.side_effect = [DESKTOP.replace('AMI BIOS', 'Chipset Driver'), DESKTOP]
        msi._load_once(page, URL)
        page.wait_for_selector.assert_called_once()

    def test_empty_or_denied_first_host_tries_existing_alternate(self):
        for first_html in ("<body>Support is loading</body>", DENIED):
            with self.subTest(first_html=first_html):
                page = MagicMock()
                def load(_page, url):
                    page.content.return_value = first_html if "www.msi.com" in url else DESKTOP
                with patch.object(msi, "_load_once", side_effect=load) as loader, \
                        patch.object(msi, "_save_debug_html") as save:
                    self.assertEqual(msi._fetch_html_with_page(page, URL), DESKTOP)
                self.assertEqual(loader.call_count, 2)
                save.assert_called_once()

    def test_both_hosts_fail_without_returning_a_previous_boards_page(self):
        page = MagicMock()
        page.content.return_value = DESKTOP
        with patch.object(msi, "_load_once", side_effect=RuntimeError("http:403")), \
                patch.object(msi, "_save_debug_html") as save:
            with self.assertRaisesRegex(RuntimeError, "www.msi.com.*us.msi.com"):
                msi._fetch_html_with_page(page, URL)
        self.assertEqual(save.call_count, 2)

    def test_fetch_statistics_record_alternate_host_attempts(self):
        page = MagicMock()
        page.content.return_value = DESKTOP
        stats = {}
        with patch.object(msi, '_load_once', side_effect=[RuntimeError('http:403'), None]), \
                patch.object(msi, '_save_debug_html'):
            self.assertEqual(msi._fetch_html_with_page(page, URL, stats=stats), DESKTOP)
        self.assertEqual(stats, {'fetch_attempts': 2, 'fetch_host': 'us.msi.com'})
        self.sleep.assert_called_once_with(10)

    def test_pacing_callback_runs_for_each_host_including_fallback(self):
        page, wait = MagicMock(), MagicMock()
        page.content.return_value = DESKTOP
        with patch.object(msi, '_load_once', side_effect=[RuntimeError('http:429'), None]), \
                patch.object(msi, '_save_debug_html'):
            msi._fetch_html_with_page(page, URL, wait_for_request=wait)
        self.assertEqual(wait.call_count, 2)
        self.sleep.assert_called_once_with(10)

    def test_missing_page_does_not_trigger_rate_limit_cooldown(self):
        page = MagicMock()
        page.content.return_value = DESKTOP
        with patch.object(msi, '_load_once', side_effect=[RuntimeError('http:404'), None]), \
                patch.object(msi, '_save_debug_html'):
            msi._fetch_html_with_page(page, URL)
        self.sleep.assert_not_called()

    def test_latest_two_returns_failed_result_when_both_hosts_fail(self):
        with patch.object(msi, "_fetch_html", side_effect=RuntimeError("msi:fetch-failed; http:403")):
            result = msi.latest_two("Test", URL)
        self.assertFalse(result["ok"])
        self.assertEqual(result["versions"], [])
        self.assertIn("http:403", result["error"])

    def test_batch_continues_after_one_board_fails_and_closes_browser(self):
        browser, context, page = MagicMock(), MagicMock(), MagicMock()
        context.new_page.return_value = page
        with patch.object(msi, "sync_playwright"), \
                patch.object(msi, "_new_context", return_value=(browser, context)), \
                patch.object(msi, "_fetch_html_with_page", side_effect=[RuntimeError("http:403"), DESKTOP]), \
                patch.object(msi, "_save_debug_html"):
            results = msi.latest_many([{"model": "First", "url": URL}, {"model": "Second", "url": URL}])
        self.assertFalse(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["versions"][0]["version"], "7D75v1R4")
        self.assertEqual(results[0]['fetch_mode'], 'failed')
        self.assertGreaterEqual(results[1]['fetch_seconds'], 0)
        self.assertEqual(context.new_page.call_count, 2)
        self.assertEqual(page.close.call_count, 2)
        context.close.assert_called_once()
        browser.close.assert_called_once()

    def test_page_close_error_does_not_stop_the_next_board(self):
        browser, context, page = MagicMock(), MagicMock(), MagicMock()
        context.new_page.return_value = page
        page.close.side_effect = RuntimeError('page already closed')
        with patch.object(msi, 'sync_playwright'), \
                patch.object(msi, '_new_context', return_value=(browser, context)), \
                patch.object(msi, '_fetch_html_with_page', return_value=DESKTOP), \
                patch.object(msi, '_save_debug_html'):
            results = msi.latest_many([{'model': 'One', 'url': URL}, {'model': 'Two', 'url': URL}])
        self.assertTrue(all(result['ok'] for result in results))
        browser.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
