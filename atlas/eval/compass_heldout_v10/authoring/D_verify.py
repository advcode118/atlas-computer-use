#!/usr/bin/env python3
"""Live verifier for suite D. GET-only rederivation plus headless-Chromium evidence checks."""
from __future__ import annotations

import argparse
import json
import math
import re
import html as htmlmod
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
KEYS = ROOT / 'D.json'
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'}
TIMEOUT = 15


def norm(s):
    return re.sub(r'\s+', ' ', str(s).replace('\u00a0', ' ')).strip()


def norm_ci(s):
    return norm(s).lower()


def get(url, as_json=False):
    r = requests.get(url, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    if as_json:
        return r.json()
    r.encoding = r.encoding or 'utf-8'
    return r.text


def soup_text(html):
    return norm(BeautifulSoup(html, 'html.parser').get_text(' ', strip=True))


def first_fact(html, label):
    # Parse the fact paragraph from raw HTML first; one legacy page contains malformed
    # attributes and inconsistent strong/anchor ordering that confuses HTML parsers.
    m = re.search(re.escape(label), html)
    if m:
        endpos = html.find('</p>', m.start())
        if endpos >= 0:
            frag = html[m.start():endpos]
            txt = norm(htmlmod.unescape(re.sub(r'<[^>]+>', '', frag)))
            if txt.startswith(label):
                return norm(txt[len(label):])
    soup = BeautifulSoup(html, 'html.parser')
    for p in soup.find_all('p'):
        txt = norm(p.get_text(' ', strip=True))
        if txt.startswith(label):
            return norm(txt[len(label):])
    raise ValueError(f'missing fact {label}')


def metric_after_label(html, label):
    i = html.find(label)
    if i < 0:
        # markup sometimes splits the final colon into a sibling span
        i = html.find(label.rstrip(':'))
    if i < 0:
        raise ValueError(f'missing label {label}')
    chunk = html[i:i + 3500]
    m = re.search(r'\(([\d,]+(?:\.\d+)?)\s*(?:kg/m|N|MPa)', chunk)
    if not m:
        raise ValueError(f'missing metric for {label}')
    return float(m.group(1).replace(',', ''))


def wood_page(url):
    html = get(url)
    common = first_fact(html, 'Common Name(s):')
    sci_html = first_fact(html, 'Scientific Name:')
    # Remove any tags already flattened by first_fact; scientific names contain no extra words.
    return {
        'html': html,
        'common_first': norm(common.split(',')[0]),
        'common_names': [norm(x) for x in common.split(',')],
        'scientific_name': norm(sci_html),
        'weight': int(metric_after_label(html, 'Average Dried Weight')),
        'janka': int(metric_after_label(html, 'Janka Hardness')),
        'mor': float(metric_after_label(html, 'Modulus of Rupture')),
    }


def tvmaze_regular(show_id):
    show = get(f'https://api.tvmaze.com/shows/{show_id}', True)
    eps = get(f'https://api.tvmaze.com/shows/{show_id}/episodes', True)
    reg = [e for e in eps if e.get('type') == 'regular']
    return show, reg


def vite_default(page, hid):
    html = get(f'https://v4.vitejs.dev/config/{page}.html')
    soup = BeautifulSoup(html, 'html.parser')
    h = soup.find('h2', id=hid)
    if not h:
        raise ValueError(f'missing section {hid}')
    ul = h.find_next_sibling('ul')
    if not ul:
        raise ValueError(f'missing type/default list {hid}')
    txt = norm(ul.get_text(' ', strip=True))
    m = re.search(r'Default:\s*(?:<[^>]+>)?("[^"]+"|\'[^\']+\'|[^ ]+)', txt)
    if not m:
        raise ValueError(f'missing default {hid}')
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        val = val[1:-1]
    return val


def derive_DS1():
    d = wood_page('https://www.wood-database.com/english-oak/')
    return {
        'common_names': d['common_names'][:2],
        'scientific_name': d['scientific_name'],
        'average_dried_weight_kg_m3': d['weight'],
        'janka_hardness_n': d['janka'],
        'modulus_of_rupture_mpa': d['mor'],
    }


def derive_DS2():
    j = get('https://api.zippopotam.us/us/90210', True)
    p0 = j['places'][0]
    return {
        'country': j['country'],
        'country_abbreviation': j['country abbreviation'],
        'post_code': j['post code'],
        'place_count': len(j['places']),
        'first_place_name': p0['place name'],
        'first_state': p0['state'],
        'first_latitude': p0['latitude'],
        'first_longitude': p0['longitude'],
    }


def derive_DM1():
    show, reg = tvmaze_regular(1)
    s2 = [e for e in reg if e.get('season') == 2]
    return {
        'show_name': show['name'],
        'show_status': show['status'],
        'total_regular_episode_count': len(reg),
        'season_count': len({e['season'] for e in reg}),
        'season2_episode_count': len(s2),
        'season2_first_airdate': min(e['airdate'] for e in s2),
        'season2_last_airdate': max(e['airdate'] for e in s2),
        'season2_total_runtime_minutes': sum(e.get('runtime') or 0 for e in s2),
    }


def spec_value(text, label, pattern):
    m = re.search(re.escape(label) + r'\s*:?\s*' + pattern, text, re.I)
    if not m:
        raise ValueError(f'missing spec {label}')
    return m.group(1)


def derive_DM2():
    overview = get('https://corpo.viarail.ca/en/train-fleet')
    osoup = BeautifulSoup(overview, 'html.parser')
    loco_tiles = [norm(h.get_text(' ', strip=True)) for h in osoup.find_all('h4') if norm(h.get_text(' ', strip=True)).startswith('Locomotives -')]
    details = {}
    for slug in ('locomotives-f40ph-2', 'locomotives-p42dc'):
        html = get(f'https://corpo.viarail.ca/en/train-fleet/{slug}')
        soup = BeautifulSoup(html, 'html.parser')
        h1 = norm(soup.find('h1').get_text(' ', strip=True))
        model = h1.split('Locomotives - ', 1)[1]
        text = norm(soup.get_text(' ', strip=True))
        details[model] = {
            'horsepower': int(spec_value(text, 'Horsepower', r'([\d,]+)').replace(',', '')),
            'weight': int(spec_value(text, 'Weight', r'([\d,]+)\s*kg').replace(',', '')),
            'top': spec_value(text, 'Top speed', r'([\d,\-]+)\s*km/h'),
            'built': spec_value(text, 'Built between', r'(.+?)\s+Number of units in fleet'),
            'engine': spec_value(text, 'Engine', r'([^\s]+)'),
        }
    f = details['F40PH-2']; p = details['P42DC']
    def end_year(v):
        years = [int(x) for x in re.findall(r'(?:19|20)\d{2}', v['built'])]
        return max(years)
    return {
        'locomotive_tile_count': len(loco_tiles),
        'higher_horsepower_model': max(details, key=lambda m: details[m]['horsepower']),
        'horsepower_difference': abs(p['horsepower'] - f['horsepower']),
        'lighter_model_by_listed_weight': min(details, key=lambda m: details[m]['weight']),
        'weight_difference_kg': abs(p['weight'] - f['weight']),
        'earlier_built_model': min(details, key=lambda m: end_year(details[m])),
        'p42dc_top_speed_kmh': int(p['top'].split('-')[-1]),
        'f40ph2_engine': f['engine'],
        'p42dc_engine': p['engine'],
    }


def derive_DM3():
    public = vite_default('shared-options', 'publicdir')
    cache = vite_default('shared-options', 'cachedir')
    port = vite_default('server-options', 'server-port')
    outdir = vite_default('build-options', 'build-outdir')
    assets = vite_default('build-options', 'build-assetsdir')
    target = vite_default('build-options', 'build-target')
    chunk = vite_default('build-options', 'build-chunksizewarninglimit')
    return {
        'default_public_dir': public,
        'default_cache_dir': cache,
        'default_server_port': int(port),
        'default_build_out_dir': outdir,
        'default_build_assets_dir': assets,
        'default_build_target': target,
        'chunk_size_warning_limit_kb': int(chunk),
    }


def derive_DL1():
    urls = [
        'https://www.wood-database.com/english-oak/',
        'https://www.wood-database.com/white-oak/',
        'https://www.wood-database.com/hard-maple/',
        'https://www.wood-database.com/black-walnut/',
    ]
    rows = [wood_page(u) for u in urls]
    ranked = sorted(rows, key=lambda x: x['weight'], reverse=True)
    names = [x['common_first'] for x in ranked]
    weights = [x['weight'] for x in rows]
    mors = [x['mor'] for x in rows]
    hi_mor = max(rows, key=lambda x: x['mor'])
    return {
        'weight_ranking_desc': names,
        'heaviest_species': names[0],
        'lightest_species': names[-1],
        'highest_minus_lowest_weight_kg_m3': max(weights) - min(weights),
        'total_weight_kg_m3': sum(weights),
        'species_over_700kg_count': sum(1 for x in weights if x > 700),
        'highest_modulus_species': hi_mor['common_first'],
        'highest_minus_lowest_modulus_mpa': round(max(mors) - min(mors), 1),
    }


def derive_DL2():
    got_show, got = tvmaze_regular(82)
    dex_show, dex = tvmaze_regular(161)
    got_rt = sum(e.get('runtime') or 0 for e in got)
    dex_rt = sum(e.get('runtime') or 0 for e in dex)
    counts = {got_show['name']: len(got), dex_show['name']: len(dex)}
    runtimes = {got_show['name']: got_rt, dex_show['name']: dex_rt}
    premieres = {got_show['name']: got_show['premiered'], dex_show['name']: dex_show['premiered']}
    return {
        'game_of_thrones_episode_count': len(got),
        'dexter_episode_count': len(dex),
        'larger_episode_count_show': max(counts, key=counts.get),
        'episode_count_difference': abs(len(got) - len(dex)),
        'earlier_premiere_show': min(premieres, key=premieres.get),
        'combined_season_count': len({e['season'] for e in got}) + len({e['season'] for e in dex}),
        'combined_regular_runtime_minutes': got_rt + dex_rt,
        'longer_total_runtime_show': max(runtimes, key=runtimes.get),
    }


def meal_lookup(mid):
    j = get(f'https://www.themealdb.com/api/json/v1/1/lookup.php?i={mid}', True)
    return j['meals'][0]


def derive_DL3():
    ids = ['52771', '52772', '52874', '52959', '53065']
    meals = [meal_lookup(x) for x in ids]
    counts = []
    for m in meals:
        counts.append(sum(1 for k in range(1, 21) if (m.get(f'strIngredient{k}') or '').strip()))
    names = [m['strMeal'] for m in meals]
    sushi = next(m for m in meals if m['strMeal'] == 'Sushi')
    return {
        'input_meal_names': names,
        'ingredient_counts_in_input_order': counts,
        'most_ingredients_meal': names[counts.index(max(counts))],
        'total_ingredient_entries': sum(counts),
        'seafood_meal_count': sum(1 for m in meals if m['strCategory'] == 'Seafood'),
        'meals_with_fewer_than_10_ingredients_count': sum(1 for x in counts if x < 10),
        'vegetarian_meal_count': sum(1 for m in meals if m['strCategory'] == 'Vegetarian'),
        'first_ingredient_of_sushi': sushi['strIngredient1'],
    }


DERIVERS = {k[7:]: globals()[k] for k in list(globals()) if k.startswith('derive_')}


def match_value(got, spec):
    typ = spec['type']
    if typ == 'int_exact':
        return isinstance(got, int) and not isinstance(got, bool) and got == int(spec['value'])
    if typ == 'number_close':
        return isinstance(got, (int, float)) and not isinstance(got, bool) and abs(float(got) - float(spec['value'])) <= float(spec.get('tol', 0.01)) + 1e-9
    if typ == 'exact_ci':
        allowed = [spec['value']] + list(spec.get('aliases', []))
        return isinstance(got, str) and norm_ci(got) in {norm_ci(x) for x in allowed}
    if typ == 'ordered_list_ci':
        return isinstance(got, list) and [norm_ci(x) for x in got] == [norm_ci(x) for x in spec['value']]
    if typ == 'ordered_int_list':
        return isinstance(got, list) and got == [int(x) for x in spec['value']]
    if typ == 'bool_exact':
        return got is spec['value']
    raise ValueError(f'unsupported check type {typ}')


def evidence_ok(task, browser):
    corpus = []
    errors = []
    for url in task['live_evidence']['urls']:
        page = browser.new_page()
        try:
            page.goto(url, wait_until='load', timeout=15000)
            txt = page.evaluate('document.body ? document.body.innerText : ""')
            corpus.append(txt)
        except Exception as e:
            errors.append(f'{url}: {type(e).__name__}: {e}')
        finally:
            page.close()
    combined = '\n'.join(corpus)
    missing = [tok for tok in task.get('evidence_tokens', []) if tok.lower() not in combined.lower()]
    return not errors and not missing, errors, missing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='')
    args = ap.parse_args()
    wanted = {x.strip() for x in args.only.split(',') if x.strip()}
    suite = json.loads(KEYS.read_text(encoding='utf-8'))
    tasks = [t for t in suite['tasks'] if not wanted or t['id'] in wanted]
    if not tasks:
        print('no matching tasks')
        return 2

    problems = False
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print(f'playwright import error: {e}')
        return 2

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(user_agent=UA['User-Agent'], viewport={'width': 1365, 'height': 900})
        context.route('**/*', lambda route: route.abort() if route.request.resource_type in {'image', 'media', 'font'} else route.continue_())
        for t in tasks:
            tid = t['id']
            try:
                got = DERIVERS[tid]()
                bad = []
                for field, spec in t['checks'].items():
                    if field not in got:
                        bad.append(f'{field}:missing')
                    elif not match_value(got[field], spec):
                        bad.append(f'{field}:got={got[field]!r}')
                ev_ok, ev_errors, missing = evidence_ok(t, context)
                if ev_errors:
                    bad.append('browser:' + '; '.join(ev_errors[:2]))
                if missing:
                    bad.append('evidence missing:' + ','.join(missing))
                if bad:
                    print(f'{tid} MISMATCH {"; ".join(bad)}')
                    problems = True
                else:
                    print(f'{tid} OK')
            except Exception as e:
                print(f'{tid} ERROR {type(e).__name__}: {e}')
                problems = True
        browser.close()
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
