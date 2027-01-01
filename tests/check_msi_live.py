"""Read-only MSI benchmark with independent release-table verification."""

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
from vendors import msi


def source_releases(html):
    soup = BeautifulSoup(html, 'html.parser')
    releases = []
    for row in soup.select('table.specTable:not(.specTable--mobile) tbody > tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) < 3 or 'bios' not in cells[0].get_text().lower():
            continue
        version = cells[1].get_text(' ', strip=True).split('(')[0].strip()
        if not re.fullmatch(r'[A-Za-z0-9]+v[A-Za-z0-9.]+', version):
            continue
        date = cells[2].get_text(strip=True).replace('/', '-').replace('.', '-')
        date = datetime.strptime(date, '%Y-%m-%d').date().isoformat()
        release = {'version': version, 'date': date}
        if release not in releases:
            releases.append(release)
    return sorted(releases, key=lambda release: release['date'], reverse=True)


def main():
    config = yaml.safe_load((ROOT / 'config.yml').read_text(encoding='utf-8'))
    items = [{'model': item['name'], 'url': item.get('url')}
             if isinstance(item, dict) else {'model': item}
             for item in config['vendors']['msi']]
    previous = {row['model']: row['versions'] for row in
                json.loads((ROOT / 'docs/data.json').read_text(encoding='utf-8')) if row['vendor'] == 'MSI'}
    started = time.perf_counter()
    results = msi.latest_many(items)
    elapsed = time.perf_counter() - started
    errors = []
    if len(results) != len(items):
        errors.append('Result count does not match the configured boards')
    changed = []
    for result in results:
        model = result['model']
        if not result.get('ok') or len(result.get('versions', [])) != 2:
            errors.append(f'{model}: {result.get("error", "missing latest/previous release")}')
            continue
        if result['versions'] != previous.get(model):
            changed.append({'model': model, 'previous': previous.get(model), 'now': result['versions']})
        try:
            filename = re.sub(r'[^A-Za-z0-9_-]+', '-', model).strip('-_') + '.html'
            rows = source_releases((ROOT / 'cache/msi-debug' / filename).read_text(encoding='utf-8'))
            if rows[:2] != result['versions']:
                raise ValueError(f'source rows {rows[:2]!r} != result {result["versions"]!r}')
            result['source_verified'] = True
        except Exception as error:
            errors.append(f'{model}: source verification failed: {error}')
    report = {'elapsed_seconds': round(elapsed, 3), 'boards_checked': len(items),
              'source_verified': sum(bool(row.get('source_verified')) for row in results),
              'changed_boards': changed, 'results': results, 'errors': errors}
    output = ROOT / 'cache/msi-debug/benchmark.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))
    summary = os.getenv('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as file:
            file.write(f'## MSI live benchmark\n\n- Elapsed: {elapsed:.1f} seconds\n'
                       f'- Source-verified boards: {report["source_verified"]}/{len(items)}\n'
                       f'- Changed BIOS results: {len(changed)}\n- Errors: {len(errors)}\n\n'
                       '| Board | Seconds | Method | Attempts |\n| --- | ---: | --- | ---: |\n')
            for result in results:
                file.write(f'| {result["model"]} | {result.get("fetch_seconds", 0):.2f} | '
                           f'{result.get("fetch_mode", "failed")} | {result.get("fetch_attempts", 0)} |\n')
    if errors:
        raise SystemExit('\n'.join(errors))


if __name__ == '__main__':
    main()
