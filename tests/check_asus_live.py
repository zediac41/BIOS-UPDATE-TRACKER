"""Read-only ASUS benchmark with independent verification of saved API releases."""

from datetime import date
import json
import os
from pathlib import Path
import sys
import time

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vendors import asus


def source_releases(payload):
    categories = payload['Result']['Obj']
    releases, seen = [], set()
    for category in categories:
        if 'bios' not in category.get('Name', '').lower():
            continue
        for entry in category.get('Files', []):
            version = str(entry.get('Version', '')).strip()
            if not version.isdigit() or not 3 <= len(version) <= 5 or version in seen:
                continue
            raw_date = entry.get('ReleaseDate') or entry.get('Date')
            normalized = str(raw_date).replace('/', '-').replace('.', '-')[:10]
            released = date.fromisoformat(normalized).isoformat()
            seen.add(version)
            if 'beta' in str(entry.get('Title', '')).lower():
                version += ' (Beta version)'
            releases.append({'version': version, 'date': released})
    return sorted(releases, key=lambda release: release['date'], reverse=True)


def main():
    os.environ['ASUS_SAVE_JSON'] = '1'
    os.environ['ASUS_SAVE_HTML'] = '1'
    config = yaml.safe_load((ROOT / 'config.yml').read_text(encoding='utf-8'))
    items = [{'model': item['name'], 'url': item.get('url')}
             if isinstance(item, dict) else {'model': item}
             for item in config['vendors']['asus']]
    previous = {row['model']: row['versions'] for row in
                json.loads((ROOT / 'docs/data.json').read_text(encoding='utf-8')) if row['vendor'] == 'ASUS'}
    started = time.perf_counter()
    results = asus.latest_many(items)
    elapsed = time.perf_counter() - started
    errors, changed = [], []
    if len(results) != len(items):
        errors.append('Result count does not match the configured boards')
    for result in results:
        model = result['model']
        if not result.get('ok') or len(result.get('versions', [])) != 2:
            errors.append(f'{model}: {result.get("error", "missing latest/previous release")}')
            continue
        if result['versions'] != previous.get(model):
            changed.append({'model': model, 'previous': previous.get(model), 'now': result['versions']})
        try:
            source = ROOT / result['fetch_source']
            if source.suffix != '.json':
                raise ValueError('HTML fallback needs independent source review')
            rows = source_releases(json.loads(source.read_text(encoding='utf-8')))
            if rows[:2] != result['versions']:
                raise ValueError(f'source releases {rows[:2]!r} != result {result["versions"]!r}')
            result['source_verified'] = True
        except Exception as error:
            errors.append(f'{model}: source verification failed: {error}')
    report = {'elapsed_seconds': round(elapsed, 3), 'boards_checked': len(items),
              'source_verified': sum(bool(row.get('source_verified')) for row in results),
              'changed_boards': changed, 'results': results, 'errors': errors}
    output = ROOT / 'cache/asus-debug/benchmark.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))
    summary = os.getenv('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as file:
            file.write(f'## ASUS live benchmark\n\n- Elapsed: {elapsed:.1f} seconds\n'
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
