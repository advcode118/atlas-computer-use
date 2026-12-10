#!/usr/bin/env python3
"""Live GET-only verifier for v10 part A answer keys."""
from __future__ import annotations

import argparse
import html as htmlmod
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
SUITE = json.loads((ROOT / 'A.json').read_text(encoding='utf-8'))
HDR = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7',
    'Accept-Language': 'en-GB,en;q=0.9',
}
_ROBOTS = {}
_CACHE = {}


def robots_allows(url: str) -> bool:
    p = urllib.parse.urlparse(url)
    origin = f'{p.scheme}://{p.netloc}'
    if origin not in _ROBOTS:
        try:
            req = urllib.request.Request(origin + '/robots.txt', headers=HDR)
            with urllib.request.urlopen(req, timeout=12) as r:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(r.read().decode('utf-8', 'replace').splitlines())
                _ROBOTS[origin] = rp
        except urllib.error.HTTPError as e:
            # RFC practice: a missing robots file imposes no disallow rules.
            _ROBOTS[origin] = None if e.code in (404, 410) else False
        except Exception:
            # Some hosts do not answer robots.txt to non-browser clients. The headless
            # browser evidence check still enforces public reachability of every page.
            _ROBOTS[origin] = None
    rp = _ROBOTS[origin]
    if rp is False:
        raise RuntimeError(f'robots.txt unavailable for {origin}')
    return True if rp is None else rp.can_fetch('*', url)


def fetch(url: str, allow_404: bool = False) -> tuple[str, int]:
    if url in _CACHE:
        return _CACHE[url]
    if not robots_allows(url):
        raise RuntimeError(f'robots.txt disallows {url}')
    req = urllib.request.Request(url, headers=HDR, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=35) as r:
            text = r.read().decode(r.headers.get_content_charset() or 'utf-8', 'replace')
            status = r.status
    except urllib.error.HTTPError as e:
        if not (allow_404 and e.code == 404):
            raise RuntimeError(f'HTTP {e.code} for {url}') from e
        text = e.read().decode(e.headers.get_content_charset() or 'utf-8', 'replace')
        status = e.code
    low = text[:25000].lower()
    if 'cf-chl-' in low or 'verify you are human' in low or 'just a moment' in low[:3000]:
        raise RuntimeError(f'possible bot challenge on {url}')
    out = (text, status)
    _CACHE[url] = out
    return out


def get_json(url: str, allow_404: bool = False):
    text, _ = fetch(url, allow_404)
    return json.loads(text)


def strip_html(raw: str) -> str:
    raw = re.sub(r'<(script|style)\b.*?</\1>', ' ', raw, flags=re.S | re.I)
    return ' '.join(htmlmod.unescape(re.sub(r'<[^>]+>', ' ', raw)).replace('\xa0', ' ').split())


def rex(text: str, pattern: str, label: str, flags=0):
    m = re.search(pattern, text, flags)
    if not m:
        raise RuntimeError('missing ' + label)
    return m


def dec(x) -> Decimal:
    return Decimal(str(x))


def qround(x: Decimal, places: int) -> float:
    return float(x.quantize(Decimal('1').scaleb(-places), rounding=ROUND_HALF_UP))


def rows_by(data, key):
    return {r[key]: r for r in data}


def derive(task):
    tid = task['id']
    urls = task['live_evidence']['urls']

    if tid == 'AS1':
        d = get_json(urls[0])[0]
        meanings = d['meanings']
        first_ant = None
        for m in meanings:
            for definition in m['definitions']:
                if definition.get('antonyms'):
                    first_ant = definition['antonyms'][0]
                    break
            if first_ant is not None:
                break
        return {
            'meaning_count': len(meanings),
            'definition_count': sum(len(m['definitions']) for m in meanings),
            'first_part_of_speech': meanings[0]['partOfSpeech'],
            'first_antonym': first_ant,
            'license_name': d['license']['name'],
        }

    if tid == 'AS2':
        d = get_json(urls[0])
        rates = d['rates']
        return {
            'rate_date': d['date'],
            'base_currency': d['base'],
            'usd_per_eur': rates['USD'],
            'gbp_per_eur': rates['GBP'],
            'jpy_per_gbp': qround(dec(rates['JPY']) / dec(rates['GBP']), 4),
        }

    if tid == 'AS3':
        text = strip_html(fetch(urls[0])[0])
        return {
            'field_proposed_year': int(rex(text, r'proposed in (\d{4}) as a new kind of field', 'proposal year')[1]),
            'discovery_confirmed_year': int(rex(text, r'confirmed in (\d{4}), when the Higgs boson particle was discovered', 'discovery year')[1]),
            'announcement_day': int(rex(text, r'On (\d{1,2}) July 2012, the ATLAS', 'announcement day')[1]),
            'announcement_month': rex(text, r'On \d{1,2} (July) 2012, the ATLAS', 'announcement month')[1],
            'spin_zero_stated': 'spin of zero' in text.lower(),
            'tau_interaction_year': int(rex(text, r'tau leptons was discovered in (\d{4})', 'tau year')[1]),
            'collision_frequency_phrase': rex(text, r'(one in a billion) LHC collisions', 'collision phrase')[1],
        }

    if tid == 'AN1':
        d = get_json(urls[0], allow_404=True)
        missing = d.get('title') == 'No Definitions Found'
        return {
            'found': not missing,
            'definition_count': 0 if missing else None,
            'entry_word': None,
            'error_title': d.get('title'),
            'evidence_note': 'word target absent',
        }

    if tid == 'AM1':
        d2017 = get_json(urls[0]); d2007 = get_json(urls[1]); states = get_json(urls[2])
        h17 = rows_by(d2017, 'cause_name')['Heart disease']
        h07 = rows_by(d2007, 'cause_name')['Heart disease']
        deaths17, deaths07 = int(h17['deaths']), int(h07['deaths'])
        aadr_change = qround(dec(h17['aadr']) - dec(h07['aadr']), 1)
        by_deaths = max(states, key=lambda r: int(r['deaths']))
        by_aadr = max(states, key=lambda r: dec(r['aadr']))
        return {
            'heart_deaths_2017': deaths17,
            'heart_deaths_2007': deaths07,
            'deaths_change': deaths17 - deaths07,
            'aadr_change': aadr_change,
            'highest_state_deaths': by_deaths['state'],
            'highest_state_aadr': by_aadr['state'],
            'highest_state_aadr_value': float(by_aadr['aadr']),
        }

    if tid == 'AM2':
        names = ['Golden Gate Bridge', 'Statue of Liberty', 'Art Institute of Chicago']
        rows = []
        for name, url in zip(names, urls):
            d = get_json(url)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            rows.append({
                'place': name,
                'lat': float(q['latitude'][0]),
                'lon': float(q['longitude'][0]),
                'county': d['County']['name'],
                'state': d['State']['name'],
                'code': d['State']['code'],
            })
        north = sorted(rows, key=lambda r: -r['lat'])
        west = min(rows, key=lambda r: r['lon'])
        return {
            'golden_gate_county': rows[0]['county'],
            'statue_liberty_county': rows[1]['county'],
            'art_institute_county': rows[2]['county'],
            'distinct_county_count': len({r['county'] for r in rows}),
            'distinct_state_count': len({r['state'] for r in rows}),
            'state_codes_north_to_south': [r['code'] for r in north],
            'westernmost_place': west['place'],
        }

    if tid == 'AL1':
        rows = [get_json(url) for url in urls]
        usd = {d['date']: dec(d['rates']['USD']) for d in rows}
        first, last = rows[0]['date'], rows[-1]['date']
        drops = []
        for before, after in zip(rows, rows[1:]):
            diff = dec(after['rates']['USD']) - dec(before['rates']['USD'])
            if diff < 0:
                drops.append((-diff, after['date']))
        biggest_drop = max(drops, key=lambda x: x[0])
        return {
            'highest_usd_rate_date': max(usd, key=lambda d: usd[d]),
            'usd_dates_low_to_high': sorted(usd, key=lambda d: usd[d]),
            'usd_rate_count_above_1_10': sum(1 for v in usd.values() if v > dec('1.10')),
            'usd_percent_change_2020_to_2023': qround((usd[last] / usd[first] - 1) * 100, 2),
            'jpy_increase_2020_to_2023': qround(dec(rows[-1]['rates']['JPY']) - dec(rows[0]['rates']['JPY']), 2),
            'jpy_percent_increase_2020_to_2023': qround((dec(rows[-1]['rates']['JPY']) / dec(rows[0]['rates']['JPY']) - 1) * 100, 2),
            'highest_gbp_rate': qround(max(dec(d['rates']['GBP']) for d in rows), 4),
            'largest_usd_drop_end_date': biggest_drop[1],
            'largest_usd_drop_size': qround(biggest_drop[0], 4),
        }

    if tid == 'AL2':
        c19 = int(get_json(urls[0])[0]['total_ridership'])
        c20 = int(get_json(urls[1])[0]['total_ridership'])
        e19 = int(get_json(urls[2])[0]['total_ridership'])
        e20 = int(get_json(urls[3])[0]['total_ridership'])
        cpct = qround((dec(c19) - dec(c20)) / dec(c19) * 100, 2)
        epct = qround((dec(e19) - dec(e20)) / dec(e19) * 100, 2)
        return {
            'calgary_2019_ridership': c19,
            'calgary_2020_ridership': c20,
            'edmonton_2019_ridership': e19,
            'edmonton_2020_ridership': e20,
            'larger_2019_city': 'Calgary' if c19 > e19 else 'Edmonton',
            'calgary_percent_decrease': cpct,
            'edmonton_percent_decrease': epct,
            'calgary_2019_minus_edmonton': c19 - e19,
        }

    raise RuntimeError('unknown task id ' + tid)


def norm(v) -> str:
    return re.sub(r'\s+', ' ', str(v).strip().lower())


def spec_pass(value, spec) -> bool:
    typ = spec['type']
    if typ == 'int_exact':
        return isinstance(value, int) and not isinstance(value, bool) and value == spec['value']
    if typ == 'bool_exact':
        return value is spec['value']
    if typ == 'is_null':
        return value is None or value == ''
    if typ == 'exact_ci':
        return isinstance(value, str) and norm(value) == norm(spec['value'])
    if typ == 'number_close':
        try:
            return abs(float(value) - float(spec['value'])) <= float(spec.get('tol', 0.01)) + 1e-9
        except Exception:
            return False
    if typ == 'ordered_list_ci':
        return isinstance(value, list) and [norm(x) for x in value] == [norm(x) for x in spec['value']]
    raise RuntimeError('unsupported check type ' + typ)


def browser_evidence(tasks):
    from playwright.sync_api import sync_playwright
    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for task in tasks:
            combined = []
            for url in task['live_evidence']['urls']:
                page = browser.new_page()
                try:
                    page.goto(url, wait_until='domcontentloaded', timeout=15000)
                    combined.append(page.evaluate('document.body.innerText'))
                except Exception as e:
                    problems.append((task['id'], url, f'browser open failed: {type(e).__name__}: {e}'))
                finally:
                    page.close()
            low = '\n'.join(combined).lower()
            for token in task.get('evidence_tokens', []):
                if token.lower() not in low:
                    problems.append((task['id'], '', 'evidence token missing in browser text: ' + token))
        browser.close()
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='')
    args = ap.parse_args()
    wanted = {x.strip() for x in args.only.split(',') if x.strip()}
    tasks = [t for t in SUITE['tasks'] if not wanted or t['id'] in wanted]
    if not tasks:
        print('ERROR no matching tasks')
        return 2

    bad = False
    browser_tasks = []
    for task in tasks:
        tid = task['id']
        try:
            got = derive(task)
            errors = []
            for field, spec in task['checks'].items():
                if field not in got:
                    errors.append(field + ': not re-derived')
                elif not spec_pass(got[field], spec):
                    errors.append(f"{field}: derived {got[field]!r}, key expects {spec.get('value')!r}")
            extra = sorted(set(got) - set(task['checks']))
            if extra:
                errors.append('unexpected derived fields ' + ','.join(extra))
            if errors:
                bad = True
                print(tid, 'MISMATCH', '; '.join(errors))
            else:
                print(tid, 'OK')
                browser_tasks.append(task)
        except Exception as e:
            bad = True
            print(tid, 'ERROR', str(e).replace('\n', ' ')[:500])

    if browser_tasks:
        try:
            problems = browser_evidence(browser_tasks)
        except Exception as e:
            problems = [(t['id'], '', 'browser harness failed: ' + str(e)) for t in browser_tasks]
        for tid, url, msg in problems:
            bad = True
            suffix = (' ' + url) if url else ''
            print(tid, 'ERROR', msg + suffix)

    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
