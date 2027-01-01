from pathlib import Path
import unittest

from bs4 import BeautifulSoup

from vendors import gigabyte


FIXTURE = Path(__file__).parent / 'fixtures/gigabyte_bios_rows.html'


class GigabyteParsingTests(unittest.TestCase):
    def setUp(self):
        self.html = FIXTURE.read_text(encoding='utf-8')

    def test_previous_release_is_not_f1_with_the_latest_releases_date(self):
        self.assertEqual(gigabyte._parse_versions(self.html)[:2], [
            {'version': 'F12', 'date': '2026-12-07'},
            {'version': 'F12E', 'date': '2026-10-19'},
        ])

    def test_each_version_keeps_its_own_row_date(self):
        rows = gigabyte._parse_versions(self.html)
        self.assertEqual({r['version']: r['date'] for r in rows}, {
            'F12': '2026-12-07', 'F12E': '2026-10-19', 'F11': '2026-05-21',
            'F2': '2025-02-05', 'F1': '2024-09-24',
        })

    def test_f1_is_allowed_when_it_really_is_the_previous_version(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        for row in soup.select('tr.item-group')[:3]:
            row.decompose()
        self.assertEqual(gigabyte._parse_versions(str(soup)), [
            {'version': 'F2', 'date': '2025-02-05'},
            {'version': 'F1', 'date': '2024-09-24'},
        ])

    def test_missing_date_is_not_borrowed_from_another_row(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        soup.select_one('.item-date').clear()
        rows = gigabyte._parse_versions(str(soup))
        self.assertNotIn('F12', [r['version'] for r in rows])

    def test_same_version_in_desktop_and_mobile_is_deduplicated(self):
        self.assertEqual(len(gigabyte._parse_versions(self.html + self.html)), 5)

    def test_unlinked_release_note_is_not_a_bios_release(self):
        self.assertEqual(gigabyte._parse_versions(
            '<div>BIOS notes: F1 was replaced on Dec 7, 2026.</div>'
        ), [])

    def test_all_affected_prefixes_keep_the_correct_previous_release(self):
        for current in ('F10', 'F11', 'F12', 'F13'):
            with self.subTest(current=current):
                soup = BeautifulSoup(self.html, 'html.parser')
                fields = soup.select('.item-version')
                fields[0].string = current
                fields[1].string = current + 'e'
                rows = gigabyte._parse_versions(str(soup))
                self.assertEqual([r['version'] for r in rows[:2]], [current, current + 'E'])

    def test_version_cell_wins_over_historical_reference_or_url_query(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        row = soup.select_one('tr.item-group')
        row.select_one('.item-info').string = 'BIOS update; older F1 had different settings.'
        row.select_one('a')['href'] = 'https://download.gigabyte.com/FileList/BIOS/mb_bios_latest.zip?v=F99'
        self.assertEqual(gigabyte._parse_versions(str(soup))[0], {'version': 'F12', 'date': '2026-12-07'})

    def test_driver_rows_are_not_bios_even_if_the_notes_mention_bios(self):
        html = self.html.replace('/FileList/BIOS/', '/FileList/Driver/')
        self.assertEqual(gigabyte._parse_versions(html), [])

    def test_beta_label_on_one_row_does_not_leak_into_other_rows(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        soup.select('.item-version')[1].string = 'F12e (Beta version)'
        self.assertEqual(gigabyte._parse_versions(str(soup))[:2], [
            {'version': 'F12', 'date': '2026-12-07'},
            {'version': 'F12E (Beta version)', 'date': '2026-10-19'},
        ])

    def test_legacy_cards_stay_within_the_nearest_release_card(self):
        html = '''<section id="support-dl-bios">
          <div><span>F13</span><span>2026-12-07</span><a class="button" href="/download/F13">Download</a></div>
          <div><span>F1</span><span>2024-09-24</span><a class="button" href="/download/F1">Download</a></div>
        </section>'''
        self.assertEqual(gigabyte._parse_versions(html), [
            {'version': 'F13', 'date': '2026-12-07'}, {'version': 'F1', 'date': '2024-09-24'},
        ])

    def test_filename_does_not_take_a_version_from_its_query(self):
        html = '''<section id="support-dl-bios"><table><tbody><tr>
          <td>BIOS F12 2026-12-07</td>
          <td><a href="https://download.gigabyte.com/FileList/BIOS/latest.zip?version=F1">Download</a></td>
        </tr></tbody></table></section>'''
        self.assertEqual(gigabyte._parse_versions(html), [{'version': 'F12', 'date': '2026-12-07'}])

    def test_missing_version_cell_does_not_use_a_reference_in_the_notes(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        row = soup.select_one('tr.item-group')
        row.select_one('.item-version').clear()
        row.select_one('.item-info').string = 'BIOS notes refer to F1.'
        self.assertNotIn('F12', [r['version'] for r in gigabyte._parse_versions(str(soup))])

    def test_two_recent_releases_may_legitimately_have_the_same_date(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        soup.select('.item-date')[1].string = 'Dec 7, 2026'
        rows = gigabyte._parse_versions(str(soup))
        self.assertEqual({r['version'] for r in rows[:2]}, {'F12', 'F12E'})

    def test_reordered_rows_still_sort_by_the_release_date(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        body = soup.select_one('tbody')
        for row in list(body.select('tr')):
            body.insert(0, row.extract())
        self.assertEqual([r['version'] for r in gigabyte._parse_versions(str(soup))[:2]], ['F12', 'F12E'])


if __name__ == '__main__':
    unittest.main()
