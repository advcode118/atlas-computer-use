import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
TASKS = json.loads((ROOT / 'A.json').read_text(encoding='utf-8'))['tasks']
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8',
}


def clean(s):
    return re.sub(r'\s+', ' ', str(s).replace('\xa0', ' ')).strip()


_GET_CACHE = {}
_HOST_LAST_VISIT = {}


def throttle_host(url):
    host = url.split('/')[2]
    spacing = 8.0 if host.endswith('brickset.com') else 0.0
    if spacing:
        wait = spacing - (time.time() - _HOST_LAST_VISIT.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _HOST_LAST_VISIT[host] = time.time()


def get(url):
    if url in _GET_CACHE:
        return _GET_CACHE[url]
    last = None
    for attempt in range(3):
        try:
            throttle_host(url)
            r = requests.get(url, headers=HEADERS, timeout=25)
            if r.status_code == 200:
                _GET_CACHE[url] = r
                return r
            last = RuntimeError(f'HTTP {r.status_code} for {url}')
        except Exception as e:
            last = e
        time.sleep(0.8 + attempt)
    raise last


def soup(url):
    return BeautifulSoup(get(url).text, 'html.parser')


def page_text(url):
    return clean(soup(url).get_text(' ', strip=True))


def brick_details(url):
    s = soup(url)
    out = {}
    for dtg in s.find_all('dt'):
        dd = dtg.find_next_sibling('dd')
        if dd:
            key = clean(dtg.get_text(' ', strip=True)).rstrip(':')
            out.setdefault(key, clean(dd.get_text(' ', strip=True)))
    return out


def bl_record(url):
    s = soup(url)
    out = {}
    for dtg in s.find_all('dt'):
        dd = dtg.find_next_sibling('dd')
        if not dd:
            continue
        key = clean(dtg.get_text(' ', strip=True)).rstrip(':')
        if key == 'Languages':
            out[key] = [clean(x) for x in dd.get_text('|', strip=True).split('|') if clean(x)]
        else:
            out[key] = clean(dd.get_text(' ', strip=True))
    return out


def cisa_row(url):
    s = soup(url)
    a = s.find('article')
    if not a:
        raise ValueError('missing catalog result article')
    cve = clean(a.select_one('.c-teaser__title').get_text(' ', strip=True))
    vuln_text = clean(a.select_one('.c-teaser__vuln-name').get_text(' ', strip=True))
    out = {
        'vendor_project': clean(a.select_one('.c-teaser__meta').get_text(' ', strip=True)),
        'cve': cve,
        'vulnerability_name': vuln_text.split(':', 1)[0].strip(),
        'cwes': [clean(x.get_text(' ', strip=True)).rstrip('|').strip() for x in a.select('.c-teaser__cwe')],
    }
    for li in a.select('li'):
        txt = clean(li.get_text(' ', strip=True))
        if txt.startswith('Date Added:'):
            out['date_added'] = txt.split(':', 1)[1].strip()
        elif txt.startswith('Due Date:'):
            out['due_date'] = txt.split(':', 1)[1].strip()
        elif txt.startswith('Known To Be Used in Ransomware Campaigns?'):
            out['ransomware_status'] = txt.rsplit(' ', 1)[-1]
    for key in ('date_added', 'due_date', 'ransomware_status'):
        if key not in out:
            raise ValueError(f'missing {key}')
    return out


def fifa_match(page_url):
    mid = page_url.rstrip('/').split('/')[-1]
    api = f'https://api.fifa.com/api/v3/calendar/{mid}?language=en'
    r = get(api)
    d = r.json()
    def team_name(team):
        return team['TeamName'][0]['Description']
    home = team_name(d['Home'])
    away = team_name(d['Away'])
    winner_id = d.get('Winner')
    winner = home if winner_id == d['Home']['IdTeam'] else away if winner_id == d['Away']['IdTeam'] else None
    return {
        'stage': d['StageName'][0]['Description'],
        'home': home,
        'away': away,
        'home_score': int(d['HomeTeamScore']),
        'away_score': int(d['AwayTeamScore']),
        'home_penalties': int(d.get('HomeTeamPenaltyScore') or 0),
        'away_penalties': int(d.get('AwayTeamPenaltyScore') or 0),
        'winner': winner,
        'winner_score': int(d['HomeTeamScore'] if winner == home else d['AwayTeamScore']) if winner else None,
        'stadium': d['Stadium']['Name'][0]['Description'],
    }


def enc_year(url, kind):
    text = page_text(url)
    if kind == 'titanic':
        m = re.search(r'sank in April (\d{4})', text)
    elif kind == 'eiffel':
        m = re.search(r'World Exhibition of (\d{4})', text)
    elif kind == 'colosseum':
        m = re.search(r'construction \(a\.d\.\s*(\d+)\s*[–-]\s*(\d+)\)', text)
    else:
        raise ValueError(kind)
    if not m:
        raise ValueError(f'year not found for {kind}')
    return int(m.group(2) if kind == 'colosseum' else m.group(1))


def derive_as1():
    b = brick_details('https://brickset.com/sets/75192-1/Millennium-Falcon')
    return {
        'set_number': b['Number'], 'set_name': b['Name'], 'theme': b['Theme'], 'subtheme': b['Subtheme'],
        'year_released': int(b['Year released']), 'piece_count': int(b['Pieces']),
        'minifigure_count': int(re.match(r'\d+', b['Minifigs']).group(0)), 'designer': b['Designer'],
    }


def derive_as2():
    c = cisa_row('https://www.cisa.gov/known-exploited-vulnerabilities-catalog?field_cve=CVE-2021-44228')
    return {
        'vendor_project': c['vendor_project'], 'cve_id': c['cve'], 'vulnerability_name': c['vulnerability_name'],
        'date_added': c['date_added'], 'due_date': c['due_date'], 'cwe_count': len(c['cwes']),
        'ransomware_status': c['ransomware_status'],
    }


def derive_as3():
    url = 'https://www.encyclopedia.com/literature-and-arts/art-and-architecture/architecture/eiffel-tower'
    s = soup(url)
    text = clean(s.get_text(' ', strip=True))
    place_year = re.search(r'erected in ([^,]+) for the World Exhibition of (\d{4})', text)
    person = re.search(r'designed and built by the French engineer ([^(]+) \((\d{4})[–-](\d{4})\)', text)
    height = re.search(r'height of (\d+) metres \((\d+) ft\)', text)
    if not (place_year and person and height):
        raise ValueError('Eiffel fact pattern missing')
    return {
        'subject': clean(s.find('h1').get_text(' ', strip=True)),
        'city': place_year.group(1).strip(),
        'world_exhibition_year': int(place_year.group(2)),
        'designer': person.group(1).strip(),
        'designer_birth_year': int(person.group(2)),
        'designer_death_year': int(person.group(3)),
        'height_metres': int(height.group(1)),
        'height_feet': int(height.group(2)),
    }


def derive_an1():
    u = 'https://searcharchives.bl.uk/?q=zxqvltatlantisnonexistent'
    s = soup(u)
    text = clean(s.get_text(' ', strip=True))
    links = [a for a in s.select('a[href^="/catalog/"]') if re.match(r'^/catalog/\d', a.get('href', ''))]
    if 'No entries found' in text:
        result_count = 0
    elif '1 entry found' in text:
        result_count = 1
    else:
        m = re.search(r'(\d+) entries found', text)
        result_count = int(m.group(1)) if m else -1
    exact = None
    for a in links:
        if 'zxqvltatlantisnonexistent' in clean(a.get_text(' ', strip=True)).lower():
            exact = clean(a.get_text(' ', strip=True))
            break
    return {
        'found': exact is not None,
        'record_title': exact,
        'shelfmark': None,
        'result_count': result_count,
        'returned_result_count': len(links),
        'evidence_note': 'catalogue target absent' if exact is None else 'catalogue target present',
    }


def derive_am1():
    t = brick_details('https://brickset.com/sets/10294-1/Titanic')
    e = brick_details('https://brickset.com/sets/10307-1/Eiffel-Tower')
    tp, ep = int(t['Pieces']), int(e['Pieces'])
    ty, ey = int(t['Year released']), int(e['Year released'])
    return {
        'titanic_piece_count': tp, 'eiffel_piece_count': ep, 'combined_piece_count': tp + ep,
        'piece_difference': abs(tp - ep), 'larger_piece_set_name': t['Name'] if tp > ep else e['Name'],
        'earlier_release_set_name': t['Name'] if ty < ey else e['Name'], 'release_year_gap': abs(ty - ey),
        'shared_theme': t['Theme'] if t['Theme'] == e['Theme'] else '',
        'landmark_subtheme_count': sum(x.get('Subtheme') == 'Landmarks' for x in (t, e)),
    }


def derive_am2():
    urls = [
        'https://searcharchives.bl.uk/catalog/040-001102110',
        'https://searcharchives.bl.uk/catalog/032-002102746',
        'https://searcharchives.bl.uk/catalog/040-002039546',
    ]
    rows = [bl_record(u) for u in urls]
    magna, alice, leo = rows
    ordered = [r['Reference (shelfmark)'] for r in sorted(rows, key=lambda r: int(r['Start Date']))]
    spans = {r['Reference (shelfmark)']: int(r['End Date']) - int(r['Start Date']) for r in rows}
    return {
        'magna_carta_start_year': int(magna['Start Date']), 'alice_end_year': int(alice['End Date']),
        'leonardo_start_year': int(leo['Start Date']), 'ordered_shelfmarks_by_start_year': ordered,
        'total_language_entries': sum(len(r['Languages']) for r in rows),
        'single_item_extent_count': sum(r['Extent'] == '1 item' for r in rows),
        'fonds_record_count': sum(r['Record Type (Level)'] == 'Fonds' for r in rows),
        'leonardo_folio_count': int(re.search(r'(\d+)\s+folios', leo['Extent']).group(1)),
        'longest_cataloged_span_shelfmark': max(spans, key=spans.get),
    }


def derive_am3():
    urls = [
        'https://www.fifa.com/en/match-centre/match/17/255711/285075/400128143',
        'https://www.fifa.com/en/match-centre/match/17/255711/285075/400128142',
        'https://www.fifa.com/en/match-centre/match/17/255711/285077/400128145',
    ]
    ms = [fifa_match(u) for u in urls]
    final = ms[2]
    return {
        'semi_final_one_winner': ms[0]['winner'], 'semi_final_two_winner': ms[1]['winner'], 'final_winner': final['winner'],
        'total_match_goals': sum(m['home_score'] + m['away_score'] for m in ms),
        'total_winner_goals': sum(m['winner_score'] for m in ms),
        'penalty_shootout_match_count': sum((m['home_penalties'] + m['away_penalties']) > 0 for m in ms),
        'final_home_penalty_score': final['home_penalties'], 'final_away_penalty_score': final['away_penalties'],
        'lusail_stadium_match_count': sum(m['stadium'] == 'Lusail Stadium' for m in ms),
        'largest_regulation_win_margin': max(abs(m['home_score'] - m['away_score']) for m in ms),
    }


def derive_al1():
    cves = ['CVE-2021-44228', 'CVE-2022-22965', 'CVE-2022-30190', 'CVE-2023-23397']
    rows = [cisa_row('https://www.cisa.gov/known-exploited-vulnerabilities-catalog?field_cve=' + c) for c in cves]
    for r in rows:
        r['added_d'] = dt.date.fromisoformat(r['date_added'])
        r['due_d'] = dt.date.fromisoformat(r['due_date'])
        r['window'] = (r['due_d'] - r['added_d']).days
    earliest = min(rows, key=lambda r: r['added_d'])
    latest = max(rows, key=lambda r: r['added_d'])
    shortest = min(rows, key=lambda r: r['window'])
    return {
        'earliest_added_cve': earliest['cve'], 'latest_added_cve': latest['cve'],
        'catalog_span_days': (latest['added_d'] - earliest['added_d']).days,
        'shortest_due_window_cve': shortest['cve'], 'shortest_due_window_days': shortest['window'],
        'total_cwe_references': sum(len(r['cwes']) for r in rows),
        'microsoft_entry_count': sum(r['vendor_project'].startswith('Microsoft |') for r in rows),
        'remote_code_execution_count': sum('Remote Code Execution' in r['vulnerability_name'] for r in rows),
        'distinct_vendor_count': len({r['vendor_project'].split('|')[0].strip() for r in rows}),
    }


def derive_al2():
    urls = [
        'https://searcharchives.bl.uk/catalog/040-001102725',
        'https://searcharchives.bl.uk/catalog/040-001102971',
        'https://searcharchives.bl.uk/catalog/032-002169711',
        'https://searcharchives.bl.uk/catalog/040-002039546',
    ]
    rows = [bl_record(u) for u in urls]
    spans = {r['Reference (shelfmark)']: int(r['End Date']) - int(r['Start Date']) for r in rows}
    multi = [r['Reference (shelfmark)'] for r in rows if r['Extent'].startswith('2 parchment codices')]
    return {
        'earliest_start_year': min(int(r['Start Date']) for r in rows),
        'latest_end_year': max(int(r['End Date']) for r in rows),
        'longest_span_shelfmark': max(spans, key=spans.get), 'longest_span_years': max(spans.values()),
        'total_language_entries': sum(len(r['Languages']) for r in rows),
        'file_record_count': sum(r['Record Type (Level)'] == 'File' for r in rows),
        'multi_codex_shelfmark': multi[0] if multi else None,
        'two_or_more_language_record_count': sum(len(r['Languages']) >= 2 for r in rows),
        'cotton_collection_count': sum('Cotton Collection' in r.get('Project / Collection', '') for r in rows),
        'ordered_shelfmarks_by_start_year': [r['Reference (shelfmark)'] for r in sorted(rows, key=lambda r: int(r['Start Date']))],
    }


def derive_al3():
    bt = brick_details('https://brickset.com/sets/10294-1/Titanic')
    be = brick_details('https://brickset.com/sets/10307-1/Eiffel-Tower')
    bc = brick_details('https://brickset.com/sets/10276-1/Colosseum')
    hist = {
        'Titanic': enc_year('https://www.encyclopedia.com/social-sciences/encyclopedias-almanacs-transcripts-and-maps/titanic', 'titanic'),
        'Eiffel Tower': enc_year('https://www.encyclopedia.com/literature-and-arts/art-and-architecture/architecture/eiffel-tower', 'eiffel'),
        'Colosseum': enc_year('https://www.encyclopedia.com/religion/encyclopedias-almanacs-transcripts-and-maps/colosseum', 'colosseum'),
    }
    rows = [(b['Name'], int(b['Year released']), int(b['Pieces']), b.get('Subtheme', '')) for b in (bt, be, bc)]
    gaps = {name: year - hist[name] for name, year, pieces, sub in rows}
    return {
        'titanic_release_year': int(bt['Year released']), 'eiffel_release_year': int(be['Year released']),
        'colosseum_release_year': int(bc['Year released']),
        'titanic_historical_year': hist['Titanic'], 'eiffel_historical_year': hist['Eiffel Tower'],
        'colosseum_historical_year': hist['Colosseum'],
        'titanic_year_gap': gaps['Titanic'], 'eiffel_year_gap': gaps['Eiffel Tower'], 'colosseum_year_gap': gaps['Colosseum'],
        'largest_gap_subject': max(gaps, key=gaps.get), 'smallest_gap_subject': min(gaps, key=gaps.get),
        'combined_piece_count': sum(x[2] for x in rows), 'landmark_subtheme_count': sum(x[3] == 'Landmarks' for x in rows),
    }


DERIVERS = {
    'AS1': derive_as1, 'AS2': derive_as2, 'AS3': derive_as3, 'AN1': derive_an1,
    'AM1': derive_am1, 'AM2': derive_am2, 'AM3': derive_am3,
    'AL1': derive_al1, 'AL2': derive_al2, 'AL3': derive_al3,
}


def norm(v):
    s = str(v).translate(str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"', '–': '-', '—': '-', '\xa0': ' '}))
    return re.sub(r'\s+', ' ', s).strip().lower()


def check_value(got, spec):
    typ = spec['type']
    if typ == 'int_exact':
        return isinstance(got, int) and not isinstance(got, bool) and got == int(spec['value'])
    if typ == 'exact_ci':
        return isinstance(got, str) and norm(got) == norm(spec['value'])
    if typ == 'bool_exact':
        return got is spec['value']
    if typ == 'is_null':
        return got is None or got == ''
    if typ == 'ordered_list_ci':
        return isinstance(got, list) and [norm(x) for x in got] == [norm(x) for x in spec['value']]
    raise ValueError(f'unsupported check type {typ}')


def compare(task, got):
    bad = []
    for field, spec in task.get('checks', {}).items():
        if field not in got or not check_value(got[field], spec):
            bad.append(field)
    return bad


_BROWSER_TEXT_CACHE = {}


def browser_evidence(task, page):
    urls = task['live_evidence']['urls']
    texts = []
    errors = []
    for url in urls:
        if url in _BROWSER_TEXT_CACHE:
            texts.append(_BROWSER_TEXT_CACHE[url])
            continue
        try:
            host = url.split('/')[2]
            spacing = 8.0 if host.endswith('brickset.com') else 0.4
            last = _HOST_LAST_VISIT.get(host, 0.0)
            wait = spacing - (time.time() - last)
            if wait > 0:
                page.wait_for_timeout(int(wait * 1000))
            resp = page.goto(url, wait_until='domcontentloaded', timeout=15000)
            _HOST_LAST_VISIT[host] = time.time()
            if resp is not None and resp.status >= 400:
                errors.append(f'HTTP {resp.status}')
            page.wait_for_timeout(2500 if 'fifa.com' in url else 700)
            txt = page.locator('body').inner_text(timeout=5000)
            if not txt.strip():
                errors.append('empty body')
            texts.append(txt)
            if resp is not None and resp.status < 400:
                _BROWSER_TEXT_CACHE[url] = txt
        except Exception as e:
            errors.append(str(e).split('\n')[0])
    combined = '\n'.join(texts).lower()
    missing = [tok for tok in task.get('evidence_tokens', []) if tok.lower() not in combined]
    if missing:
        errors.append('missing evidence tokens')
    return errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='')
    args = ap.parse_args()
    wanted = {x.strip() for x in args.only.split(',') if x.strip()}
    tasks = [t for t in TASKS if not wanted or t['id'] in wanted]
    results = {}
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    try:
        for task in tasks:
            tid = task['id']
            state = 'OK'
            try:
                got = DERIVERS[tid]()
                bad = compare(task, got)
                ev_errors = browser_evidence(task, page)
                if bad or ev_errors:
                    state = 'MISMATCH' if bad else 'ERROR'
            except Exception:
                state = 'ERROR'
            results[tid] = state
            print(f'{tid} {state}', flush=True)
    finally:
        browser.close()
        pw.stop()
    return 0 if results and all(x == 'OK' for x in results.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
