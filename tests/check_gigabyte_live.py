"""Read-only GitHub benchmark with an independent check of captured release rows."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time

from bs4 import BeautifulSoup
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vendors import gigabyte


def source_releases(html):
    soup = BeautifulSoup(html, 'html.parser')
    releases = []
    for row in soup.select('tr.item-group'):
        if not row.select_one('a[href*="FileList/BIOS/"]'):
            continue
        version, date = row.select_one('.item-version'), row.select_one('.item-date')
        if version is None or date is None:
            continue
        label = version.get_text(' ', strip=True)
        match = re.search(r'\bF\d{1,3}[A-Z]?\b', label, re.I)
        if not match:
            continue
        date_label = date.get_text(' ', strip=True)
        for fmt in ('%b %d, %Y', '%B %d, %Y', '%Y/%m/%d', '%Y-%m-%d'):
            try:
                parsed_date = datetime.strptime(date_label, fmt).date().isoformat()
                break
            except ValueError:
                pass
        else:
            raise ValueError(f'Unrecognized source date: {date_label!r}')
        value = match.group().upper()
        if 'beta' in label.lower():
            value += ' (Beta version)'
        release = {'version': value, 'date': parsed_date}
        if release not in releases:
            releases.append(release)
    return releases


def main():
    os.environ['GIGABYTE_SAVE_HTML'] = '1'
    config = yaml.safe_load((ROOT / 'config.yml').read_text(encoding='utf-8'))
    items = [{'model': item['name'], 'url': item.get('url')}
             if isinstance(item, dict) else {'model': item}
             for item in config['vendors']['gigabyte']]
    started = time.perf_counter()
    results = gigabyte.latest_many(items)
    elapsed = time.perf_counter() - started
    errors = []
    if len(results) != len(items):
        errors.append('Result count does not match the configured boards')
    for result in results:
        model = result['model']
        if not result.get('ok') or len(result.get('versions', [])) != 2:
            errors.append(f'{model}: {result.get("error", "missing latest/previous release")}')
            continue
        filename = re.sub(r'[^A-Za-z0-9._-]+', '_', result['url'])[:120] + '.html'
        try:
            rows = source_releases((ROOT / 'cache/gigabyte-debug' / filename).read_text(encoding='utf-8'))
            if rows[:2] != result['versions']:
                raise ValueError(f'source rows {rows[:2]!r} != result {result["versions"]!r}')
            result['source_verified'] = True
        except Exception as error:
            errors.append(f'{model}: source verification failed: {error}')
    report = {'elapsed_seconds': round(elapsed, 3), 'boards_checked': len(items),
              'source_verified': sum(bool(r.get('source_verified')) for r in results),
              'results': results, 'errors': errors}
    output = ROOT / 'cache/gigabyte-debug/benchmark.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))
    summary = os.getenv('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as file:
            file.write(f'## Gigabyte live benchmark\n\n'
                       f'- Elapsed: {elapsed:.1f} seconds\n'
                       f'- Source-verified boards: {report["source_verified"]}/{len(items)}\n'
                       f'- Errors: {len(errors)}\n\n'
                       '| Board | Seconds | Method | Attempts |\n| --- | ---: | --- | ---: |\n')
            for result in results:
                file.write(f'| {result["model"]} | {result.get("fetch_seconds", 0):.2f} | '
                           f'{result.get("fetch_mode", "failed")} | {result.get("fetch_attempts", 0)} |\n')
    if errors:
        raise SystemExit('\n'.join(errors))


if __name__ == '__main__':
    main()
