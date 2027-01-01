import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bios_tracker import _append_github_summary


class SummaryTests(unittest.TestCase):
    def test_timings_are_reported_without_changing_success_counts(self):
        results = [
            {'vendor': 'GIGABYTE', 'model': 'Fast', 'ok': True, 'versions': [],
             'fetch_seconds': 0.5, 'fetch_mode': 'http', 'fetch_attempts': 1},
            {'vendor': 'GIGABYTE', 'model': 'Slow|Board', 'ok': False, 'stale': True,
             'versions': [{'version': 'F12', 'date': '2026-12-07'}],
             'fetch_seconds': 20.0, 'fetch_mode': 'failed', 'fetch_attempts': 3},
            {'vendor': 'MSI', 'model': 'MSI Board', 'ok': True, 'versions': [],
             'fetch_seconds': 1.25, 'fetch_mode': 'headful', 'fetch_attempts': 1},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'summary.md'
            with patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(path)}):
                _append_github_summary(results, '2027-01-01 14:00 CST', {'asus': 10.2, 'gigabyte': 20.5})
            summary = path.read_text(encoding='utf-8')
        self.assertIn('- Successful: 2', summary)
        self.assertIn('- Showing last good result: 1', summary)
        self.assertIn('| GIGABYTE | 20.5 |', summary)
        self.assertIn('| GIGABYTE | Slow\\|Board | 20.00 | failed | 3 |', summary)
        self.assertIn('| GIGABYTE | Fast | 0.50 | http | 1 |', summary)
        self.assertIn('| MSI | MSI Board | 1.25 | headful | 1 |', summary)
        self.assertLess(summary.index('| Slow\\|Board | 20.00'), summary.index('| Fast | 0.50'))

    def test_older_results_without_metrics_still_work(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'summary.md'
            with patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(path)}):
                _append_github_summary([], '2027-01-01 14:00 CST')
            summary = path.read_text(encoding='utf-8')
        self.assertIn('- Boards checked: 0', summary)
        self.assertNotIn('Scraper Time', summary)
        self.assertNotIn('Board Fetch Details', summary)


if __name__ == '__main__':
    unittest.main()
