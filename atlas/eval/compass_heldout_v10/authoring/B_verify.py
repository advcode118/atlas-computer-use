#!/usr/bin/env python3
"""Live deterministic verifier for night v10 part B. GET-only answer derivation; no model calls."""
from __future__ import annotations
import argparse, html as hm, json, re, sys, time, urllib.error, urllib.request, urllib.robotparser
from pathlib import Path
from urllib.parse import urlparse

ROOT=Path(__file__).resolve().parent
SUITE=ROOT/'B.json'
HDR={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36','Accept':'text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5','Accept-Language':'en-GB,en;q=0.9'}
_ROBOTS={}; _PAGES={}

def exact(v): return {'type':'exact_ci','value':v}
def integer(v): return {'type':'int_exact','value':int(v)}
def number(v,dec=1): return {'type':'number_close','value':round(float(v),dec),'tol':0.000001,'decimals':dec}
def boolean(v): return {'type':'bool_exact','value':bool(v)}
def ordered(v): return {'type':'ordered_list_ci','value':v}

def check_robots(url):
    p=urlparse(url); origin=f'{p.scheme}://{p.netloc}'
    if origin not in _ROBOTS:
        try:
            with urllib.request.urlopen(urllib.request.Request(origin+'/robots.txt',headers=HDR),timeout=20) as r:
                rp=urllib.robotparser.RobotFileParser(); rp.parse(r.read().decode('utf-8','replace').splitlines()); _ROBOTS[origin]=rp
        except urllib.error.HTTPError as e:
            if e.code in (404,410): _ROBOTS[origin]=None
            else: raise RuntimeError(f'robots.txt HTTP {e.code} for {origin}') from e
    rp=_ROBOTS[origin]
    if rp is not None and not rp.can_fetch('*',url): raise RuntimeError(f'robots.txt disallows {url}')

def fetch(url):
    if url in _PAGES: return _PAGES[url]
    check_robots(url)
    last=None
    for attempt in range(3):
        try:
            req=urllib.request.Request(url,headers=HDR,method='GET')
            with urllib.request.urlopen(req,timeout=35) as r:
                if r.status!=200: raise RuntimeError(f'HTTP {r.status} for {url}')
                text=r.read().decode(r.headers.get_content_charset() or 'utf-8','replace')
            break
        except (TimeoutError,urllib.error.URLError,ConnectionError) as e:
            last=e
            if attempt==2: raise RuntimeError(f'fetch failed for {url}: {type(e).__name__}: {e}') from e
            time.sleep(1.2*(attempt+1))
    low=text[:30000].lower()
    if 'cf-chl-' in low or 'just a moment' in low or 'verify you are human' in low or 'captcha-verify' in low:
        raise RuntimeError(f'possible bot challenge on {url}')
    _PAGES[url]=text
    return text

def clean(s): return re.sub(r'\s+',' ',hm.unescape(re.sub(r'<[^>]+>',' ',s))).strip()
def strip_ss(raw): return re.sub(r'<(script|style)\b.*?</\1>',' ',raw,flags=re.S|re.I)
def text_of(raw): return clean(strip_ss(raw))

def derive_bs1():
    fetch('https://www.metoffice.gov.uk/research/climate/maps-and-data/historic-station-data')
    txt=fetch('https://www.metoffice.gov.uk/pub/data/weather/uk/climate/stationdata/heathrowdata.txt')
    lines=txt.splitlines()
    station=lines[0].strip()
    m=re.search(r'(\d+)m amsl',lines[1])
    if not m: raise RuntimeError('elevation missing')
    rows={}
    for line in lines:
        p=line.replace('#','').split()
        if len(p)>=7 and p[0].isdigit() and p[1].isdigit():
            try:
                rows[(int(p[0]),int(p[1]))]={'tmax':float(p[2].rstrip('*')),'tmin':float(p[3].rstrip('*')),'af':int(p[4].rstrip('*')),'rain':float(p[5].rstrip('*')),'sun':float(p[6].rstrip('*'))}
            except (ValueError,IndexError):
                pass
    need=[(2010,12),(2015,7),(2018,7),(2020,2)]
    if any(k not in rows for k in need): raise RuntimeError('needed Heathrow row missing')
    return {
      'station_name':exact(station),'elevation_m':integer(int(m[1])),'dec2010_air_frost_days':integer(rows[(2010,12)]['af']),
      'jul2018_tmax_c':number(rows[(2018,7)]['tmax']),'jul2018_rain_mm':number(rows[(2018,7)]['rain']),
      'jul2018_minus_jul2015_tmax_c':number(rows[(2018,7)]['tmax']-rows[(2015,7)]['tmax']),
      'feb2020_rain_mm':number(rows[(2020,2)]['rain']),'selected_rain_total_mm':number(rows[(2018,7)]['rain']+rows[(2020,2)]['rain'])}

def derive_bs2():
    x=fetch('https://www.jenkins.io/changelog/2.462.3/')
    date=clean(re.search(r"<div class='app-releases__item__date'>(.*?)</div>",x,re.S|re.I).group(1))
    counts={}
    for cls in ['security','majorbug','rfe','bug']:
        m=re.search(r"<ul class='app-releases__list app-releases__list--"+cls+r"'>(.*?)</ul>",x,re.S|re.I)
        if not m: raise RuntimeError('release list missing '+cls)
        counts[cls]=len(re.findall(r'<li\b',m.group(1),re.I))
    jm=re.search(r'<span>JDKs:\s*([^<]+)</span>',x,re.S|re.I)
    if not jm: raise RuntimeError('JDK line missing')
    jdks=[z.strip() for z in jm.group(1).split(',') if z.strip()]
    t=text_of(x)
    wm=re.search(r'Upgrade Winstone from [\d.]+\s+to\s+([\d.]+)',t,re.I)
    jm2=re.search(r'Upgrade Jetty from [\d.]+\s+to\s+([\d.]+)',t,re.I)
    if not wm or not jm2: raise RuntimeError('upgrade versions missing')
    return {'release_date':exact(date),'security_entries':integer(counts['security']),'major_bug_fix_entries':integer(counts['majorbug']),'enhancement_entries':integer(counts['rfe']),'bug_fix_entries':integer(counts['bug']),'total_listed_entries':integer(sum(counts.values())),'tested_jdk_count':integer(len(jdks)),'last_lts_supporting_java_11':boolean('last Jenkins LTS release to support Java 11' in t),'winstone_upgrade_target':exact(wm.group(1).rstrip('.')),'jetty_upgrade_target':exact(jm2.group(1).rstrip('.'))}


def derive_bm1():
    facts=text_of(fetch('https://www.metro.net/about/facts-glance/'))
    art=text_of(fetch('https://metroprimaryresources.info/blue-line-at-20-welcoming-the-first-metro-rail-project-and-its-continued-success/284/'))
    fm=re.search(r'Metro A Line\s+Opened:\s*(\d{4})',facts,re.I)
    dm=re.search(r'(July 14), 1990',art,re.I)
    sm=re.search(r'between (\d+) stations on a (\d+)-mile',art,re.I)
    pm=re.search(r'predicted daily ridership at about ([\d,]+)',art,re.I)
    rm=re.search(r'more than ([\d,]+) people rode.*?including ([\d,]+) on the first day.*?nearly ([\d,]+) on the second day',art,re.I)
    if not all([fm,dm,sm,pm,rm]): raise RuntimeError('Metro fact parse missing')
    first=int(rm.group(2).replace(',','')); second=int(rm.group(3).replace(',',''))
    year=int(fm.group(1))
    return {'facts_a_line_opening_year':integer(year),'archive_opening_month_day':exact(dm.group(1)),'archive_original_station_count':integer(sm.group(1)),'archive_original_route_miles':integer(sm.group(2)),'archive_first_day_riders':integer(first),'archive_second_day_riders':integer(second),'second_minus_first_day_riders':integer(second-first),'initial_predicted_daily_ridership':integer(pm.group(1).replace(',','')),'first_two_weeks_lower_bound_riders':integer(rm.group(1).replace(',','')),'archive_matches_facts_opening_year':boolean(year==1990)}

def medline_gene(url):
    x=fetch(url)
    start=x.find('Health Conditions Related to Genetic Changes')
    end=x.find('Other Names for This Gene',start)
    if start<0 or end<0: raise RuntimeError('Medline health section missing')
    frag=x[start:end]
    heads=[clean(m.group(1)) for m in re.finditer(r'<h3[^>]*>(.*?)</h3>',frag,re.S|re.I)]
    if not heads: raise RuntimeError('Medline condition headings missing')
    nm=re.search(r'<span class="alsocalled">(.*?)</span>',x,re.S|re.I)
    loc=re.search(r'gene is found on\s*<a[^>]*>chromosome\s*([^<]+)</a>',x,re.S|re.I)
    if not nm or not loc: raise RuntimeError('Medline name/location missing')
    return {'conditions':heads,'official':clean(nm.group(1)),'chromosome':clean(loc.group(1)).rstrip('.')}

def derive_bm2():
    genes={'BRCA1':medline_gene('https://medlineplus.gov/genetics/gene/brca1/'),'BRCA2':medline_gene('https://medlineplus.gov/genetics/gene/brca2/'),'TP53':medline_gene('https://medlineplus.gov/genetics/gene/tp53/')}
    c1=[z.lower() for z in genes['BRCA1']['conditions']]; c2=[z.lower() for z in genes['BRCA2']['conditions']]; c3=[z.lower() for z in genes['TP53']['conditions']]
    chroms=[g['chromosome'] for g in genes.values()]
    counts={k:len(g['conditions']) for k,g in genes.items()}
    most=max(counts,key=counts.get)
    return {'brca1_condition_section_count':integer(counts['BRCA1']),'brca2_condition_section_count':integer(counts['BRCA2']),'tp53_condition_section_count':integer(counts['TP53']),'total_condition_sections':integer(sum(counts.values())),'brca_shared_condition_section_count':integer(len(set(c1)&set(c2))),'all_three_share_breast_cancer':boolean(all('breast cancer' in c for c in (c1,c2,c3))),'genes_on_chromosome17_count':integer(sum(z=='17' for z in chroms)),'distinct_chromosome_count':integer(len(set(chroms))),'tp53_official_name':exact(genes['TP53']['official']),'gene_with_most_condition_sections':exact(most)}


def met_station(url):
    txt=fetch(url); lines=txt.splitlines(); station=lines[0].strip()
    em=re.search(r'(\d+)\s*(?:m|metres)\s+amsl',lines[1],re.I)
    rows={}
    for line in lines:
        p=line.replace('#','').split()
        if len(p)>=7 and p[0].isdigit() and p[1].isdigit():
            try: rows[(int(p[0]),int(p[1]))]={'tmax':float(p[2].rstrip('*')),'tmin':float(p[3].rstrip('*')),'af':int(p[4].rstrip('*')),'rain':float(p[5].rstrip('*')),'sun':float(p[6].rstrip('*'))}
            except (ValueError,IndexError): pass
    if not em or (2020,1) not in rows or (2020,7) not in rows: raise RuntimeError('station row/elevation missing')
    return {'station':station,'elev':int(em.group(1)),'jan':rows[(2020,1)],'jul':rows[(2020,7)]}

def derive_bm3():
    urls=['https://www.metoffice.gov.uk/pub/data/weather/uk/climate/stationdata/heathrowdata.txt','https://www.metoffice.gov.uk/pub/data/weather/uk/climate/stationdata/oxforddata.txt','https://www.metoffice.gov.uk/pub/data/weather/uk/climate/stationdata/sheffielddata.txt']
    st=[met_station(u) for u in urls]
    warm=max(st,key=lambda o:o['jul']['tmax']); cool=min(st,key=lambda o:o['jul']['tmax']); dry=min(st,key=lambda o:o['jul']['rain'])
    return {'station_count':integer(len(st)),'warmest_july2020_station':exact(warm['station']),'coolest_july2020_station':exact(cool['station']),'warmest_minus_coolest_tmax_c':number(warm['jul']['tmax']-cool['jul']['tmax']),'driest_july2020_station':exact(dry['station']),'total_july2020_rain_mm':number(sum(o['jul']['rain'] for o in st)),'jan2020_air_frost_total':integer(sum(o['jan']['af'] for o in st)),'all_july2020_air_frost_zero':boolean(all(o['jul']['af']==0 for o in st)),'stations_above_60m_count':integer(sum(o['elev']>60 for o in st))}

def derive_bx1():
    return {}


def h2s(raw):
    return [clean(m.group(1)) for m in re.finditer(r'<h2[^>]*>(.*?)</h2>',raw,re.S|re.I)]

def derive_bl1():
    i65=fetch('https://hibernate.org/orm/documentation/6.5/'); i66=fetch('https://hibernate.org/orm/documentation/6.6/')
    ug65=h2s(fetch('https://docs.hibernate.org/orm/6.5/userguide/html_single/'))
    ug66=h2s(fetch('https://docs.hibernate.org/orm/6.6/userguide/html_single/'))
    mg65=h2s(fetch('https://docs.hibernate.org/orm/6.5/migration-guide/'))
    mg66=h2s(fetch('https://docs.hibernate.org/orm/6.6/migration-guide/'))
    vers=[]
    for page in (i65,i66):
        m=re.search(r'Jakarta Persistence \(([\d.]+)\) Javadoc',page,re.I)
        if not m: raise RuntimeError('Jakarta Persistence version missing')
        vers.append(m.group(1))
    if len(set(vers))!=1: raise RuntimeError('Jakarta versions differ')
    userlinks=all(re.search(r'href=["\']https://docs\.hibernate\.org/orm/6\.[56]/userguide/html_single/',p,re.I) for p in (i65,i66))
    n65=[h for h in ug65 if re.match(r'^(?:[1-9]|[12]\d|30)\.\s+',h)]
    n66=[h for h in ug66 if re.match(r'^(?:[1-9]|[12]\d|30)\.\s+',h)]
    ch22=[re.sub(r'^22\.\s*','',h) for h in ug65 if h.startswith('22.')]
    if not mg65 or not mg66 or not ch22: raise RuntimeError('Hibernate guide headings missing')
    return {'jakarta_persistence_version':exact(vers[0]),'both_index_pages_link_user_guide':boolean(userlinks),'hibernate_65_userguide_h2_count':integer(len(ug65)),'hibernate_66_userguide_h2_count':integer(len(ug66)),'hibernate_65_migration_topic_count':integer(len(mg65)),'hibernate_66_migration_topic_count':integer(len(mg66)),'migration_topic_count_difference':integer(len(mg65)-len(mg66)),'numbered_chapter_sequences_identical':boolean(n65==n66),'chapter_22_title':exact(ch22[0]),'hibernate_65_first_migration_topic':exact(mg65[0]),'hibernate_66_first_migration_topic':exact(mg66[0])}

def jaxa_fields(raw):
    out={}
    for th,td in re.findall(r'<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>',raw,re.S|re.I):
        out[clean(th)]=clean(td)
    return out

def derive_bl2():
    main=fetch('https://global.jaxa.jp/projects/sas/hayabusa2/')
    inst=fetch('https://global.jaxa.jp/projects/sas/hayabusa2/instruments.html')
    orbit=fetch('https://global.jaxa.jp/projects/sas/hayabusa2/orbit.html')
    faq=fetch('https://global.jaxa.jp/projects/sas/hayabusa2/faq.html')
    f=jaxa_fields(main); mt=text_of(main); it=text_of(inst); ft=text_of(faq)
    mass=re.search(r'([\d.]+)\s*kg',f.get('Mass',''),re.I); span=re.search(r'Paddle span:\s*([\d.]+)m',f.get('Size',''),re.I)
    sample=re.search(r'weight of the collected samples amounted to ([\d.]+) grams.*?aimed for \(([\d.]+) grams\)',mt,re.I|re.S)
    markers=re.search(r'Five target markers are aboard',it,re.I); speed=re.search(r're-enter the Earth’s atmosphere at ([\d.]+) km/second',it,re.I)
    diameter=re.search(r'diameter is ([\d.]+) cm',ft,re.I); ka=re.search(r'Ka-band is about ([\d.]+) GHz',ft,re.I)
    if not all([mass,span,sample,markers,speed,diameter,ka]): raise RuntimeError('JAXA scalar missing')
    all_h3=[clean(m.group(1)) for m in re.finditer(r'<h3[^>]*>(.*?)</h3>',inst,re.S|re.I)]
    pos=inst.find('<h2>Mission instruments</h2>')
    mission_h3=[clean(m.group(1)) for m in re.finditer(r'<h3[^>]*>(.*?)</h3>',inst[pos:] if pos>=0 else '',re.S|re.I)]
    orbit_h4=[clean(m.group(1)) for m in re.finditer(r'<h4[^>]*>(.*?)</h4>',orbit,re.S|re.I)]
    steps=[h for h in orbit_h4 if re.search(r'(?:\d{4}|End of|Summer)',h)]
    qheads=[clean(m.group(0)) for m in re.finditer(r'<h3[^>]*>\s*Q\.\s*\d+',faq,re.S|re.I)]
    got=float(sample.group(1)); target=float(sample.group(2))
    return {'mass_approx_kg':integer(float(mass.group(1))),'paddle_span_m':number(float(span.group(1))),'actual_launch_date':exact(f.get('Launch Date','')),'target_body':exact(f.get('Target body','')),'scheduled_stay_months':integer(18 if '18' in f.get('Duration of stay at the asteroid','') else -1),'collected_sample_grams':number(got),'sample_to_goal_ratio':number(got/target),'orbit_step_count':integer(len(steps)),'instrument_h3_count':integer(len(all_h3)),'mission_instrument_h3_count':integer(len(mission_h3)),'target_markers_carried':integer(5),'reentry_speed_km_per_second':integer(float(speed.group(1))),'faq_question_count':integer(len(qheads)),'high_gain_antenna_diameter_cm':integer(float(diameter.group(1))),'ka_band_frequency_ghz':integer(float(ka.group(1)))}

DERIVERS={'BS1':derive_bs1,'BS2':derive_bs2,'BM1':derive_bm1,'BM2':derive_bm2,'BM3':derive_bm3,'BX1':derive_bx1,'BL1':derive_bl1,'BL2':derive_bl2}

def equivalent(a,b):
    if isinstance(a,dict) and isinstance(b,dict):
        if set(a)!=set(b): return False
        return all(equivalent(a[k],b[k]) for k in a)
    if isinstance(a,list) and isinstance(b,list): return len(a)==len(b) and all(equivalent(x,y) for x,y in zip(a,b))
    if isinstance(a,(int,float)) and isinstance(b,(int,float)) and not isinstance(a,bool) and not isinstance(b,bool): return abs(float(a)-float(b))<1e-9
    return a==b

def browser_evidence(urls,tokens):
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        raise RuntimeError('playwright import failed: '+str(e)) from e
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page()
        bodies=[]
        for u in urls:
            try:
                page.goto(u,wait_until='domcontentloaded',timeout=15000)
                page.wait_for_timeout(300)
                bodies.append(page.evaluate('document.body ? document.body.innerText : ""'))
            except Exception as e:
                browser.close(); raise RuntimeError(f'headless Chromium failed for {u}: {type(e).__name__}: {e}') from e
        browser.close()
    blob='\n'.join(bodies).lower()
    missing=[tok for tok in tokens if tok.lower() not in blob]
    if missing: raise RuntimeError('evidence tokens missing in rendered pages: '+repr(missing))

def verify_one(t):
    der=DERIVERS.get(t['id'])
    if der is None: raise RuntimeError('no live deriver implemented')
    got=der(); exp=t.get('checks',{})
    if not equivalent(got,exp):
        details=[]
        for k in sorted(set(got)|set(exp)):
            if not equivalent(got.get(k),exp.get(k)): details.append(f'{k}: live={got.get(k)!r} key={exp.get(k)!r}')
        return 'MISMATCH','; '.join(details)
    if t.get('min_distinct_urls',0): browser_evidence(t['live_evidence']['urls'],t.get('evidence_tokens',[]))
    return 'OK',''

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--only',default=''); ns=ap.parse_args()
    suite=json.loads(SUITE.read_text(encoding='utf-8'))
    only={x.strip() for x in ns.only.split(',') if x.strip()}
    bad=0
    for t in suite.get('tasks',[]):
        if only and t['id'] not in only: continue
        try:
            state,detail=verify_one(t)
        except Exception as e:
            state='ERROR'; detail=f'{type(e).__name__}: {e}'
        print(f"{t['id']} {state}"+((' '+detail) if detail and state!='OK' else ''),flush=True)
        if state!='OK': bad+=1
    return 1 if bad else 0
if __name__=='__main__': sys.exit(main())
