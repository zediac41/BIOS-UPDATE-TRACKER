import copy
import unittest
from unittest.mock import MagicMock, patch

import requests

from vendors import asus


# Synthetic releases include a firmware version that must never become a BIOS.
PAYLOAD = {'Result': {'Obj': [{'Name': 'BIOS', 'Files': [
    {'Version': '3607', 'ReleaseDate': '2026/12/23', 'Title': 'BIOS update'},
    {'Version': '3606', 'ReleaseDate': '2026/11/12', 'Title': 'Beta BIOS'},
    {'Version': '3501', 'ReleaseDate': '2026/09/01', 'Title': 'BIOS update'},
    {'Version': '19.0.5.1992v2_S', 'ReleaseDate': '2026/12/30', 'Title': 'Intel ME'},
]}]}}
VERSIONS = [
    {'version': '3607', 'date': '2026-12-23'},
    {'version': '3606 (Beta version)', 'date': '2026-11-12'},
]
URL = 'https://www.asus.com/us/supportonly/example/helpdesk_bios/'
HTML = '''<h2>BIOS</h2><div>Version 3607</div><div>2026/12/23</div>
<div>Version 3606</div><div>Beta version</div><div>2026/11/12</div>
<h2>Firmware</h2><div>Version 19.0.5.1992v2_S</div><div>2026/12/30</div>'''


def response(payload=PAYLOAD):
    result = MagicMock()
    result.json.return_value = copy.deepcopy(payload)
    return result


class AsusParsingTests(unittest.TestCase):
    def test_api_keeps_bios_dates_and_beta_but_excludes_management_firmware(self):
        self.assertEqual(asus._pick_two_sorted(asus._extract_versions_from_api(PAYLOAD)), VERSIONS)

    def test_duplicate_api_records_do_not_fill_both_result_slots(self):
        self.assertEqual(asus._pick_two_sorted(asus._extract_versions_from_api([PAYLOAD, PAYLOAD])), VERSIONS)

    def test_undated_release_sorts_after_dated_releases(self):
        self.assertEqual(asus._pick_two_sorted([{'version': '9999', 'date': None}, *VERSIONS]), VERSIONS)

    def test_date_normalization_rejects_impossible_dates(self):
        self.assertEqual(asus._normalize_iso('2026.1.2'), '2026-01-02')
        self.assertIsNone(asus._normalize_iso('2026/02/30'))

    def test_support_page_stops_before_firmware_and_keeps_beta_local(self):
        self.assertEqual(asus._extract_versions_from_support_html(HTML), VERSIONS)

    def test_single_release_remains_a_valid_result(self):
        self.assertEqual(asus._success_result('Example', URL, URL, VERSIONS[:1])['versions'], VERSIONS[:1])


class AsusFetchingTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict('os.environ', {'ASUS_SAVE_JSON': '', 'ASUS_SAVE_HTML': ''})
        env.start()
        self.addCleanup(env.stop)
        sleep = patch.object(asus.time, 'sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def test_pacer_allows_first_request_then_spaces_subsequent_requests(self):
        with patch.dict('os.environ', {'ASUS_REQUEST_INTERVAL_SECONDS': '0.5'}), \
                patch.object(asus.time, 'monotonic', side_effect=[100.0, 100.0, 100.1, 100.5]):
            wait = asus._request_pacer()
            wait()
            self.sleep.assert_not_called()
            wait()
        self.assertAlmostEqual(self.sleep.call_args.args[0], 0.4)

    def test_pacer_does_not_add_delay_after_a_slow_request(self):
        with patch.object(asus.time, 'monotonic', side_effect=[100.0, 100.0, 105.0, 105.0]):
            wait = asus._request_pacer()
            wait()
            wait()
        self.sleep.assert_not_called()

    def test_api_records_attempts_and_uses_per_request_headers(self):
        session, wait = MagicMock(), MagicMock()
        session.get.return_value = response()
        stats = {}
        items, _ = asus._call_api('Example', session=session, stats=stats, wait_for_request=wait)
        self.assertEqual(asus._pick_two_sorted(items), VERSIONS)
        self.assertEqual(stats['fetch_attempts'], 1)
        self.assertEqual(session.get.call_args.kwargs['params'], {'website': 'global', 'model': 'Example'})
        self.assertIn('application/json', session.get.call_args.kwargs['headers']['Accept'])
        self.assertEqual(session.get.call_args.kwargs['timeout'], 20)
        wait.assert_called_once()

    def test_empty_api_payload_tries_existing_alternate_website(self):
        session = MagicMock()
        session.get.side_effect = [response({}), response()]
        stats = {}
        self.assertEqual(asus._pick_two_sorted(asus._call_api('Example', session=session, stats=stats)[0]), VERSIONS)
        self.assertEqual(stats['fetch_attempts'], 2)
        self.assertEqual(session.get.call_args.kwargs['params']['website'], 'us')
        self.sleep.assert_called_once_with(0.6)

    def test_denied_api_does_not_repeat_all_four_host_combinations(self):
        session = MagicMock()
        error = requests.HTTPError('403 denied', response=MagicMock(status_code=403))
        session.get.return_value.raise_for_status.side_effect = error
        with self.assertRaisesRegex(RuntimeError, '403 denied'):
            asus._call_api('Example', session=session)
        session.get.assert_called_once()
        self.sleep.assert_not_called()

    def test_exhausted_api_combinations_do_not_sleep_after_last_attempt(self):
        session = MagicMock()
        session.get.return_value = response({})
        with self.assertRaisesRegex(RuntimeError, 'no items'):
            asus._call_api('Example', session=session)
        self.assertEqual(session.get.call_count, 4)
        self.assertEqual(self.sleep.call_count, 3)

    def test_support_fallback_does_not_inherit_api_only_headers(self):
        with asus._http_session() as session, patch.object(session, 'get', return_value=response()) as get:
            asus._call_api('Example', session=session)
            get.return_value.text = HTML
            self.assertEqual(asus._call_support_page('Example', URL, session=session)[0], VERSIONS)
            headers = get.call_args.kwargs['headers']
            self.assertIn('text/html', headers['Accept'])
            self.assertNotIn('Origin', headers)
            self.assertNotIn('Referer', headers)
            self.assertNotIn('Origin', session.headers)

    def test_all_api_boards_share_one_closed_session_and_never_start_browser(self):
        with patch.object(asus, '_http_session') as factory, \
                patch.object(asus, '_call_api', return_value=(VERSIONS, URL)) as api, \
                patch.object(asus, '_call_support_page') as fallback, \
                patch.object(asus, 'sync_playwright') as browser:
            results = asus.latest_many([{'model': 'One'}, {'model': 'Two'}])
        factory.assert_called_once()
        factory.return_value.__exit__.assert_called_once()
        shared = factory.return_value.__enter__.return_value
        self.assertTrue(all(call.kwargs['session'] is shared for call in api.call_args_list))
        self.assertEqual([row['fetch_mode'] for row in results], ['api', 'api'])
        fallback.assert_not_called()
        browser.assert_not_called()

    def test_http_fallback_reuses_the_api_session_and_keeps_board_order(self):
        with patch.object(asus, '_http_session'), \
                patch.object(asus, '_call_api', side_effect=[RuntimeError('api'), (VERSIONS, URL)]) as api, \
                patch.object(asus, '_call_support_page', return_value=(VERSIONS, URL)) as fallback:
            results = asus.latest_many([{'model': 'One'}, {'model': 'Two'}])
        self.assertIs(api.call_args_list[0].kwargs['session'], fallback.call_args.kwargs['session'])
        self.assertEqual([row['model'] for row in results], ['One', 'Two'])
        self.assertEqual([row['fetch_mode'] for row in results], ['http', 'api'])

    def test_browser_failure_does_not_discard_other_boards(self):
        browser, context, page = MagicMock(), MagicMock(), MagicMock()
        with patch.object(asus, '_http_session'), patch.object(asus, 'sync_playwright'), \
                patch.object(asus, '_new_browser_context', return_value=(browser, context, page)), \
                patch.object(asus, '_call_api', side_effect=[RuntimeError('api'), (VERSIONS, URL), RuntimeError('api')]), \
                patch.object(asus, '_call_support_page', side_effect=RuntimeError('http')), \
                patch.object(asus, '_call_support_page_browser', side_effect=[(VERSIONS, URL), RuntimeError('browser')]):
            results = asus.latest_many([{'model': 'One'}, {'model': 'Two'}, {'model': 'Three'}])
        self.assertEqual([row['fetch_mode'] for row in results], ['browser', 'api', 'failed'])
        self.assertIn('api failed', results[2]['error'])
        self.assertIn('support page failed', results[2]['error'])
        self.assertIn('browser page failed', results[2]['error'])
        context.close.assert_called_once()
        browser.close.assert_called_once()

    def test_browser_setup_failure_keeps_api_success_and_returns_failed_backup_candidate(self):
        with patch.object(asus, '_http_session'), patch.object(asus, 'sync_playwright'), \
                patch.object(asus, '_new_browser_context', side_effect=RuntimeError('launch failed')), \
                patch.object(asus, '_call_api', side_effect=[RuntimeError('api'), (VERSIONS, URL)]), \
                patch.object(asus, '_call_support_page', side_effect=RuntimeError('http')):
            results = asus.latest_many([{'model': 'One'}, {'model': 'Two'}])
        self.assertFalse(results[0]['ok'])
        self.assertTrue(results[1]['ok'])
        self.assertIn('browser setup failed', results[0]['error'])

    def test_context_close_failure_cannot_overwrite_a_successful_browser_result(self):
        browser, context = MagicMock(), MagicMock()
        context.close.side_effect = RuntimeError('already closed')
        with patch.object(asus, '_http_session'), patch.object(asus, 'sync_playwright'), \
                patch.object(asus, '_new_browser_context', return_value=(browser, context, MagicMock())), \
                patch.object(asus, '_call_api', side_effect=RuntimeError('api')), \
                patch.object(asus, '_call_support_page', side_effect=RuntimeError('http')), \
                patch.object(asus, '_call_support_page_browser', return_value=(VERSIONS, URL)):
            result = asus.latest_two('Example')
        self.assertTrue(result['ok'])
        browser.close.assert_called_once()

    def test_per_board_time_excludes_time_waiting_in_browser_fallback_queue(self):
        with patch.object(asus, '_http_session'), patch.object(asus, 'sync_playwright'), \
                patch.object(asus, '_new_browser_context', return_value=(MagicMock(), MagicMock(), MagicMock())), \
                patch.object(asus, '_call_api', side_effect=[RuntimeError('api'), (VERSIONS, URL)]), \
                patch.object(asus, '_call_support_page', side_effect=RuntimeError('http')), \
                patch.object(asus, '_call_support_page_browser', return_value=(VERSIONS, URL)), \
                patch.object(asus.time, 'perf_counter', side_effect=[0, 1, 10, 11, 20, 21]):
            results = asus.latest_many([{'model': 'One'}, {'model': 'Two'}])
        self.assertEqual([row['fetch_seconds'] for row in results], [2, 1])

    def test_single_board_and_latest_one_share_the_batch_path(self):
        with patch.object(asus, '_http_session'), patch.object(asus, '_call_api', return_value=(VERSIONS, URL)):
            result = asus.latest_one('Example', URL)
        self.assertEqual(result['url'], URL)
        self.assertEqual(result['versions'], VERSIONS[:1])

    def test_empty_batch_does_not_open_any_session(self):
        with patch.object(asus, '_http_session') as factory:
            self.assertEqual(asus.latest_many([]), [])
        factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
