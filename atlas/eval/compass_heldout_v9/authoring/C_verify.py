import argparse
import json
import math
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
SESSION = requests.Session()
SESSION.headers.update({'User-Agent': 'Mozilla/5.0 benchmark-verification'})


def fetch(url):
    response = SESSION.get(url, timeout=20)
    response.raise_for_status()
    return response.text


def soup_for(url):
    return BeautifulSoup(fetch(url), 'html.parser')


def norm_text(value):
    return re.sub(r'\s+', ' ', str(value)).strip()


def round_half_up(value, places):
    quantum = Decimal('1').scaleb(-places)
    return float(Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP))


def parse_ng(url):
    soup = soup_for(url)
    rows = {}
    for div in soup.select('div.list-row'):
        dt = div.find('dt')
        dd = div.find('dd')
        if dt and dd:
            rows[norm_text(dt.get_text(' ', strip=True))] = norm_text(dd.get_text(' ', strip=True))
    dim = rows['Dimensions']
    match = re.match(r'([0-9]+(?:\.[0-9]+)?)\s*[×x]\s*([0-9]+(?:\.[0-9]+)?)\s*cm', dim)
    if not match:
        raise ValueError(f'unparseable dimensions: {dim!r}')
    rows['height_cm'] = float(match.group(1))
    rows['width_cm'] = float(match.group(2))
    rows['area_cm2'] = rows['height_cm'] * rows['width_cm']
    rows['date_year'] = int(re.search(r'\d{4}', rows['Date made']).group(0))
    rows['acquisition_year'] = int(re.search(r'(\d{4})\s*$', rows['Acquisition credit']).group(1))
    return rows


def ng_aggregates(rows):
    return rows


def parse_bird(url):
    soup = soup_for(url)
    h1 = soup.find('h1')
    latin = soup.select_one('span.latin')
    infos = [norm_text(x.get_text(' ', strip=True)) for x in soup.select('span.info')]
    group = next((x.split(':', 1)[1].strip() for x in infos if x.startswith('Group:')), None)
    status = next((x.split(':', 1)[1].strip() for x in infos if x.startswith('UK Conservation status:')), None)
    difficulty_heading = next((norm_text(x.get_text(' ', strip=True)) for x in soup.find_all('h4') if 'Difficulty rating' in x.get_text()), None)
    difficulty = difficulty_heading.split('-', 1)[1].strip() if difficulty_heading and '-' in difficulty_heading else None
    text = norm_text(soup.get_text(' ', strip=True)).lower()
    if not all([h1, latin, group, status, difficulty]):
        raise ValueError('missing species summary field')
    return {
        'name': norm_text(h1.get_text(' ', strip=True)),
        'latin': norm_text(latin.get_text(' ', strip=True)),
        'group': group,
        'status': status,
        'difficulty': difficulty,
        'text': text,
    }


def parse_ptable(url):
    soup = soup_for(url)
    table = soup.select_one('ol#Ptable')
    if not table:
        raise ValueError('periodic table not found')
    elements = []
    period_counts = {}
    current_period = None
    for child in table.children:
        if getattr(child, 'name', None) == 'div' and 'Period' in (child.get('class') or []):
            current_period = int(child.get('data-num'))
        elif getattr(child, 'name', None) == 'li' and child.find('b'):
            number = int(child.find('b').get_text(strip=True))
            item = {
                'number': number,
                'symbol': child.find('abbr').get_text(strip=True),
                'name': child.find('em').get_text(strip=True),
                'weight_text': child.find('data').get_text(strip=True),
                'period': current_period,
            }
            elements.append(item)
            if current_period is not None:
                period_counts[current_period] = period_counts.get(current_period, 0) + 1
    by_name = {x['name']: x for x in elements}
    return elements, period_counts, by_name


def parse_mpl(url):
    soup = soup_for(url)
    sig_node = soup.select_one('dt.sig')
    if not sig_node:
        raise ValueError('signature not found')
    signature = norm_text(sig_node.get_text(' ', strip=True))
    returns_dt = next((x for x in soup.find_all('dt') if norm_text(x.get_text(' ', strip=True)).startswith('Returns')), None)
    if not returns_dt:
        raise ValueError('returns section not found')
    outer_dd = returns_dt.find_next_sibling('dd')
    inner_dl = outer_dd.find('dl') if outer_dd else None
    return_nodes = inner_dl.find_all('dt', recursive=False) if inner_dl else []
    return_texts = [norm_text(x.get_text(' ', strip=True)) for x in return_nodes]
    first_names = []
    for node in return_nodes:
        strong = node.find('strong')
        first_names.append(norm_text(strong.get_text(' ', strip=True)) if strong else norm_text(node.get_text(' ', strip=True)).split(' ', 1)[0])
    return {'signature': signature, 'return_texts': return_texts, 'first_names': first_names}


def parse_trophy_overview(url):
    soup = soup_for(url)
    entries = {}
    for heading in soup.select('h2[data-testid="heading"]'):
        container = heading.parent
        spans = container.find_all('span') if container else []
        if len(spans) < 2:
            continue
        count_text = norm_text(spans[0].get_text(' ', strip=True))
        if not count_text.isdigit():
            continue
        title = norm_text(heading.get_text(' ', strip=True))
        subtitle = norm_text(spans[-1].get_text(' ', strip=True))
        entries[title] = {'count': int(count_text), 'years_text': subtitle}
    if not entries:
        raise ValueError('trophy summary cards not found')
    return entries


def page_text(url):
    return norm_text(soup_for(url).get_text(' ', strip=True))


def parse_station(url):
    soup = soup_for(url)
    h1_node = soup.find('h1')
    if not h1_node:
        raise ValueError('station heading not found')
    h1 = norm_text(h1_node.get_text(' ', strip=True))
    hm = re.match(r'(.+?)\s*\(\s*([A-Z]{3})\s*\)', h1)
    text = norm_text(soup.get_text(' ', strip=True))
    cat = re.search(r'Step-free category\s*([ABC][123]?):', text)
    manager_node = soup.find(string=lambda x: x and x.strip() == 'Station managed by')
    manager = None
    if manager_node:
        manager = norm_text(manager_node.parent.parent.get_text(' ', strip=True)).replace('Station managed by', '', 1).strip()
    liftsec = soup.find('section', attrs={'aria-label': 'Lifts'})
    lift_text = norm_text(liftsec.get_text(' ', strip=True)) if liftsec else ''
    if not (hm and cat and manager and lift_text):
        raise ValueError('missing station field')
    return {
        'name': hm.group(1),
        'code': hm.group(2),
        'category': cat.group(1),
        'manager': manager,
        'has_lifts': 'There are lifts' in lift_text,
    }


def derive_CS1(task):
    row = parse_ng(task['live_evidence']['urls'][0])
    return {
        'full_title': row['Full title'],
        'artist': row['Artist'],
        'date_made': row['date_year'],
        'medium_and_support': row['Medium and support'],
        'inventory_number': row['Inventory number'],
        'acquisition_year': row['acquisition_year'],
        'height_cm': row['height_cm'],
        'width_cm': row['width_cm'],
    }


def derive_CS2(task):
    entries = parse_trophy_overview(task['live_evidence']['urls'][0])
    league_years = [int(x) for x in re.findall(r'\d{4}', entries['League titles']['years_text'])]
    fa_years = [int(x) for x in re.findall(r'\d{4}', entries['FA Cup']['years_text'])]
    return {
        'league_title_count': entries['League titles']['count'],
        'league_title_first_year': league_years[0],
        'league_title_latest_year': league_years[-1],
        'champions_league_count': entries['UEFA Champions League']['count'],
        'fa_cup_count': entries['FA Cup']['count'],
        'fa_cup_latest_year': fa_years[-1],
        'league_cup_count': entries['League Cup']['count'],
        'community_shield_count': entries['FA COMMUNITY SHIELD']['count'],
    }


def derive_CS3(task):
    elements, period_counts, by_name = parse_ptable(task['live_evidence']['urls'][0])
    hydrogen = by_name['Hydrogen']
    helium = by_name['Helium']
    lithium = by_name['Lithium']
    hw = float(hydrogen['weight_text'])
    hew = float(helium['weight_text'])
    return {
        'hydrogen_atomic_number': hydrogen['number'],
        'hydrogen_weight_u': hw,
        'helium_atomic_number': helium['number'],
        'helium_weight_u': hew,
        'lithium_symbol': lithium['symbol'],
        'period_one_element_count': period_counts[1],
        'helium_minus_hydrogen_weight_u': round_half_up(hew - hw, 4),
    }


def derive_CN1(task):
    soup = soup_for(task['live_evidence']['urls'][0])
    text = norm_text(soup.get_text(' ', strip=True))
    if 'Sorry, no results were found for this search.' in text:
        count = 0
        title = None
        url = None
    else:
        match = re.search(r'Your search returned\s+(\d+)\s+results?', text, re.I)
        if not match:
            raise ValueError('result count not found')
        count = int(match.group(1))
        first = soup.select_one('.result_box a[href*="/collections/online/object/"]')
        title = norm_text(first.get_text(' ', strip=True)) if first else None
        url = first.get('href') if first else None
    return {
        'found': count > 0,
        'object_title': title,
        'object_url': url,
        'result_count': count,
        'evidence_note': 'no matching collection object' if count == 0 else 'matching collection object present',
    }


def derive_CM1(task):
    rows = [parse_ng(url) for url in task['live_evidence']['urls']]
    largest = max(rows, key=lambda x: x['area_cm2'])
    return {
        'painting_count': len(rows),
        'earliest_year': min(x['date_year'] for x in rows),
        'latest_year': max(x['date_year'] for x in rows),
        'largest_area_title': largest['Full title'],
        'largest_area_cm2': round_half_up(largest['area_cm2'], 1),
        'narrowest_width_cm': min(x['width_cm'] for x in rows),
        'oil_on_canvas_count': sum(1 for x in rows if x['Medium and support'] == 'Oil on canvas'),
        'unique_artist_count': len({x['Artist'] for x in rows}),
    }


def derive_CM2(task):
    pages = [parse_mpl(url) for url in task['live_evidence']['urls']]
    plot, scatter, hist = pages
    return {
        'plot_return_type': plot['return_texts'][0],
        'scatter_return_type': scatter['return_texts'][0],
        'hist_return_component_count': len(hist['return_texts']),
        'hist_first_return_name': hist['first_names'][0],
        'signatures_with_data_keyword_count': sum(1 for x in pages if 'data = None' in x['signature']),
        'signatures_with_x_parameter_count': sum(1 for x in pages if re.search(r'\(\s*x\s*,', x['signature'])),
    }


def derive_CM3(task):
    stations = [parse_station(url) for url in task['live_evidence']['urls']]
    by_name = {x['name']: x for x in stations}
    without = [x for x in stations if not x['has_lifts']]
    return {
        'station_count': len(stations),
        'category_a_count': sum(1 for x in stations if x['category'] == 'A'),
        'category_b1_count': sum(1 for x in stations if x['category'] == 'B1'),
        'stations_with_lifts_count': sum(1 for x in stations if x['has_lifts']),
        'station_without_lifts': without[0]['name'] if without else '',
        'unique_manager_count': len({x['manager'] for x in stations}),
        'network_rail_managed_count': sum(1 for x in stations if x['manager'] == 'Network Rail'),
        'reading_station_code': by_name['Reading']['code'],
        'oxenholme_manager': by_name['Oxenholme Lake District']['manager'],
    }


def derive_CL1(task):
    rows = [parse_ng(url) for url in task['live_evidence']['urls']]
    tallest = max(rows, key=lambda x: x['height_cm'])
    widest = max(rows, key=lambda x: x['width_cm'])
    largest_area = max(rows, key=lambda x: x['area_cm2'])
    smallest_area = min(rows, key=lambda x: x['area_cm2'])
    return {
        'object_count': len(rows),
        'earliest_date_made': min(x['date_year'] for x in rows),
        'latest_date_made': max(x['date_year'] for x in rows),
        'tallest_title': tallest['Full title'],
        'widest_artist': widest['Artist'],
        'largest_area_cm2': round_half_up(largest_area['area_cm2'], 1),
        'smallest_area_inventory': smallest_area['Inventory number'],
        'acquired_in_1800s_count': sum(1 for x in rows if 1800 <= x['acquisition_year'] <= 1899),
        'mean_height_cm': round_half_up(sum(x['height_cm'] for x in rows) / len(rows), 1),
    }


def derive_CL2(task):
    urls = task['live_evidence']['urls']
    entries = parse_trophy_overview(urls[0])
    selected_names = ['League titles', 'UEFA Champions League', 'FA Cup', 'League Cup']
    selected = [entries[x] for x in selected_names]
    league_text = page_text(urls[1])
    europe_text = page_text(urls[2])
    fa_text = page_text(urls[3])
    league_cup_text = page_text(urls[4])

    def extract(pattern, text, group=1):
        match = re.search(pattern, text, re.I)
        if not match:
            raise ValueError(f'missing detail fact: {pattern}')
        return match.group(group)

    highest_name = max(selected_names, key=lambda x: entries[x]['count'])
    return {
        'page_count': len(urls),
        'league_title_count': entries['League titles']['count'],
        'champions_league_count': entries['UEFA Champions League']['count'],
        'fa_cup_count': entries['FA Cup']['count'],
        'league_cup_count': entries['League Cup']['count'],
        'selected_trophy_total': sum(x['count'] for x in selected),
        'highest_count_competition': highest_name,
        'first_league_title_year': int(extract(r'first League Championship was secured in\s+(\d{4})', league_text)),
        'first_european_entry_year': int(extract(r'first played in the European Cup in\s+(\d{4})', europe_text)),
        'first_european_success_season': extract(r'first European Cup success in\s+(\d{4}/\d{2})', europe_text),
        'first_fa_cup_win_year': int(extract(r'won the competition for the first time in\s+(\d{4})', fa_text)),
        'first_league_cup_match_year': int(extract(r'On\s+2\s+November\s+(\d{4})', league_cup_text)),
    }


def derive_CL3(task):
    stations = [parse_station(url) for url in task['live_evidence']['urls']]
    by_name = {x['name']: x for x in stations}
    return {
        'station_count': len(stations),
        'category_a_count': sum(1 for x in stations if x['category'] == 'A'),
        'category_b1_count': sum(1 for x in stations if x['category'] == 'B1'),
        'category_b2_count': sum(1 for x in stations if x['category'] == 'B2'),
        'category_b3_count': sum(1 for x in stations if x['category'] == 'B3'),
        'stations_with_lifts_count': sum(1 for x in stations if x['has_lifts']),
        'stations_without_lifts': [x['name'] for x in stations if not x['has_lifts']],
        'network_rail_managed_count': sum(1 for x in stations if x['manager'] == 'Network Rail'),
        'unique_manager_count': len({x['manager'] for x in stations}),
        'manchester_oxford_road_category': by_name['Manchester Oxford Road']['category'],
        'norwich_has_lifts': by_name['Norwich']['has_lifts'],
    }


DERIVERS = {
    'CS1': derive_CS1,
    'CS2': derive_CS2,
    'CS3': derive_CS3,
    'CN1': derive_CN1,
    'CM1': derive_CM1,
    'CM2': derive_CM2,
    'CM3': derive_CM3,
    'CL1': derive_CL1,
    'CL2': derive_CL2,
    'CL3': derive_CL3,
}


def norm_string(value):
    return re.sub(r'\s+', ' ', str(value).replace('\u2019', "'").replace('\u2018', "'").replace('\u2013', '-').replace('\u2014', '-')).strip().lower()


def parse_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return float(value)
    if isinstance(value, str):
        match = re.fullmatch(r'\s*(-?\d+(?:\.\d+)?)\s*', value.replace(',', ''))
        if match:
            return float(match.group(1))
    return None


def compare_field(got, spec):
    ctype = spec['type']
    if ctype == 'number_close':
        num = parse_number(got)
        return num is not None and abs(num - float(spec['value'])) <= float(spec.get('tol', 0.01)) + 1e-9
    if ctype == 'int_exact':
        if isinstance(got, bool):
            return False
        if isinstance(got, int):
            return got == int(spec['value'])
        if isinstance(got, float) and abs(got - round(got)) < 1e-9:
            return int(round(got)) == int(spec['value'])
        if isinstance(got, str) and re.fullmatch(r'\s*-?\d+\s*', got):
            return int(got) == int(spec['value'])
        return False
    if ctype == 'bool_exact':
        return isinstance(got, bool) and got is spec['value']
    if ctype == 'is_null':
        return got is None or got == ''
    if ctype == 'exact_ci':
        return isinstance(got, str) and norm_string(got) == norm_string(spec['value'])
    if ctype == 'ordered_list_ci':
        return isinstance(got, list) and [norm_string(x) for x in got] == [norm_string(x) for x in spec['value']]
    raise ValueError(f'unsupported check type {ctype!r}')


def compare_payload(payload, checks):
    failures = []
    for key, spec in checks.items():
        if key not in payload:
            if spec['type'] == 'is_null':
                continue
            failures.append(f'{key}: missing')
        elif not compare_field(payload[key], spec):
            failures.append(f'{key}: derived {payload[key]!r}, expected {spec["value"]!r}')
    return failures


def browser_evidence_failures(tasks):
    failures = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for task in tasks:
            task_failures = []
            for url in task['live_evidence']['urls']:
                page = browser.new_page()
                try:
                    page.goto(url, wait_until='domcontentloaded', timeout=15000)
                    page.wait_for_timeout(500)
                    body = page.evaluate('document.body ? document.body.innerText : ""')
                    missing = [tok for tok in task.get('evidence_tokens', []) if tok.lower() not in body.lower()]
                    if missing:
                        task_failures.append(f'{url}: missing evidence tokens {missing!r}')
                except Exception as exc:
                    task_failures.append(f'{url}: browser error {exc}')
                finally:
                    page.close()
            if task_failures:
                failures[task['id']] = task_failures
        browser.close()
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--only', default='')
    args = parser.parse_args()
    data = json.loads((ROOT / 'C.json').read_text(encoding='utf-8'))
    tasks = data['tasks']
    if args.only:
        wanted = {x.strip() for x in args.only.split(',') if x.strip()}
        tasks = [x for x in tasks if x['id'] in wanted]

    statuses = {}
    details = {}
    for task in tasks:
        tid = task['id']
        try:
            payload = DERIVERS[tid](task)
            failures = compare_payload(payload, task['checks'])
            statuses[tid] = 'MISMATCH' if failures else 'OK'
            if failures:
                details.setdefault(tid, []).extend(failures)
        except Exception as exc:
            statuses[tid] = 'ERROR'
            details.setdefault(tid, []).append(str(exc))

    ok_tasks = [x for x in tasks if statuses[x['id']] == 'OK']
    browser_failures = browser_evidence_failures(ok_tasks)
    for tid, errs in browser_failures.items():
        statuses[tid] = 'ERROR'
        details.setdefault(tid, []).extend(errs)

    for task in tasks:
        print(f'{task["id"]} {statuses[task["id"]]}')
    for tid, errs in details.items():
        for err in errs:
            print(f'{tid}: {err}', file=sys.stderr)
    return 1 if any(x != 'OK' for x in statuses.values()) else 0


if __name__ == '__main__':
    raise SystemExit(main())
