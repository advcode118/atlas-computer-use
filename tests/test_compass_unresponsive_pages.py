"""Offline tests for unresponsive-page fixes (modal dialogs, image-only JS links, new-tab HTTP status, script dropdowns, top iframes)."""
from __future__ import annotations

import pytest

from atlas.compass.pageweb import Web
from benchmarks.actions_v1 import fixture
from compass.actions import Tab, excerpt, render_observation, task_words, turned_away

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def site(monkeypatch):
    # 1. Modal dialog at bottom of a page with <160 elements whose long links overflow el_budget.
    long_links = "".join(
        f'<p><a href="/article-{i}-detailed-analysis-about-historical-matches-and-standings-overview">'
        f'WORLD REPORT Detailed rankings analysis and summary number {i:03d} with extra context words</a></p>'
        for i in range(110)
    )
    modal_page = (
        '<h1>Rankings</h1><button id="date-btn">28TH DECEMBER</button>'
        + long_links
        + '<div id="veil" style="position:fixed;inset:0;background:rgba(0,0,0,0.4);z-index:10"></div>'
        + '<div id="consent" role="dialog" aria-modal="true" style="position:fixed;top:40px;left:40px;width:400px;background:#fff;z-index:11">'
        + '<p>We value your privacy. Choose cookie preferences.</p>'
        + '<button onclick="document.getElementById(\'veil\').remove();document.getElementById(\'consent\').remove()">Essential Only</button>'
        + '<button onclick="document.getElementById(\'veil\').remove();document.getElementById(\'consent\').remove()">Accept All</button>'
        + '</div>'
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/modal-budget", ("Rankings", modal_page))

    # 2. Frame with a multi-input form submitted only via an image-only javascript: link.
    panel_frame = (
        '<form action="/panel-result" method="get" target="RESULT_FRAME">'
        '<a href="/panel-result?letter=a" target="RESULT_FRAME"><img src="/img/a.gif" title="Alpha" width="24" height="20"></a>'
        '<input name="author" type="text">'
        '<input name="comment" type="text">'
        '<a href="javascript:document.forms[0].submit()"><img src="/img/search2.gif" width="48" height="20" title=""></a>'
        '<a href="javascript:document.forms[0].reset()"><img src="/img/clear.gif" width="48" height="20" title=""></a>'
        '</form>'
    )
    result_frame = (
        '<p id="res">Old result: No pictures found.</p>'
        '<script>const p = new URLSearchParams(location.search);'
        'if (p.get("author")) document.getElementById("res").textContent = "Found " + p.get("author") + ": 212 x 276 cm";</script>'
    )
    host_frames = (
        '<h1>Gallery</h1>'
        '<iframe name="RESULT_FRAME" src="/panel-result" width="600" height="160"></iframe>'
        '<iframe name="PANEL_FRAME" src="/panel-search" width="600" height="120"></iframe>'
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/panel-host", ("Gallery", host_frames))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/panel-search", ("Panel", panel_frame))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/panel-result", ("Result", result_frame))

    # 3. Link opening a new tab whose HTTP status is an error (429).
    monkeypatch.setitem(
        fixture.EXTRA_PAGES,
        "/tab-opener",
        ("Opener", '<h1>Opener</h1><a target="_blank" href="/tab-limited">Open details in a new tab</a>'),
    )
    monkeypatch.setitem(fixture.TROUBLE, "/tab-limited", [429])

    # 4. Script-made dropdown button (Bootstrap Multiselect pattern) with radio and checkbox items inside <li>.
    dropdown_page = (
        '<h1>Advanced Search</h1>'
        '<div class="wrap"><select id="field-sel" style="display:none"><option value="0">--Select--</option>'
        '<option value="1">Nominee</option><option value="2">Award Category</option></select>'
        '<div class="btn-group" style="position:relative">'
        '<button type="button" id="field-btn" data-toggle="dropdown" onclick="toggle(\'field-menu\', this)">--Select--</button>'
        '<ul id="field-menu" class="dropdown-menu" style="display:none;position:absolute;background:#fff;list-style:none;padding:4px">'
        '<li class="filter"><input type="text" placeholder="Filter"></li>'
        '<li><a tabindex="0"><label class="radio"><input type="radio" name="fld" value="1" onchange="pick(\'field-btn\',\'field-menu\',\'Nominee\')"> Nominee</label></a></li>'
        '<li><a tabindex="0"><label class="radio"><input type="radio" name="fld" value="2" onchange="pick(\'field-btn\',\'field-menu\',\'Award Category\')"> Award Category</label></a></li>'
        '</ul></div></div>'
        '<div class="wrap"><select id="cat-sel" multiple style="display:none"><option value="1">Directing</option><option value="2">Cinematography</option></select>'
        '<div class="btn-group" style="position:relative">'
        '<button type="button" id="cat-btn" data-toggle="dropdown" onclick="toggle(\'cat-menu\', this)">--Choose category--</button>'
        '<ul id="cat-menu" class="dropdown-menu" style="display:none;position:absolute;background:#fff;list-style:none;padding:4px">'
        '<li><a tabindex="0"><label class="checkbox"><input type="checkbox" value="1" onchange="pickMulti(\'cat-btn\',\'Directing\')"> Directing</label></a></li>'
        '<li><a tabindex="0"><label class="checkbox"><input type="checkbox" value="2" onchange="pickMulti(\'cat-btn\',\'Cinematography\')"> Cinematography</label></a></li>'
        '</ul></div></div>'
        '<p id="chosen">None</p>'
        '<script>'
        'function toggle(id, b){const u=document.getElementById(id);const open=u.style.display==="none";u.style.display=open?"block":"none";b.setAttribute("aria-expanded",String(open));}'
        'function pick(bid,mid,val){document.getElementById(bid).textContent=val;document.getElementById(mid).style.display="none";document.getElementById(bid).setAttribute("aria-expanded","false");document.getElementById("chosen").textContent="Field: "+val;}'
        'function pickMulti(bid,val){document.getElementById(bid).textContent=val;document.getElementById("chosen").textContent+=" | Cat: "+val;}'
        '</script>'
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/script-dropdown", ("Advanced Search", dropdown_page))

    # 5. Long page (>8500 chars) with an interactive calculator iframe right near the top.
    filler = "".join(
        f"<p>Article {i}: Economic commentary covering historical trends in 2019 consumer indices and prices across regions "
        "with extended analysis paragraphs that push later document sections well past the excerpt cutoff.</p>"
        for i in range(60)
    )
    calc_host = (
        '<h1>U.S. Inflation Calculator</h1>'
        '<iframe src="/calc-widget" width="500" height="220"></iframe>'
        '<h2>Latest Articles</h2>' + filler
    )
    calc_widget = (
        '<p>Calculator Widget</p>'
        '<label for="amt">Amount</label><input id="amt" type="text">'
        '<button onclick="document.getElementById(\'out\').textContent=\'$7,873.94\'">Calculate</button>'
        '<p>That same item would cost</p><p id="out"></p>'
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/calc-host", ("Inflation Calculator", calc_host))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/calc-widget", ("Calculator", calc_widget))

    fx = fixture.ShopFixture()
    yield fx
    fx.close()


def _run(site, path, fn):
    web = Web(f"Test {site.url}{path}", commit_approved=False, fresh=True)
    tab = None
    try:
        tab = Tab(web, f"{site.url}{path}")
        return fn(tab)
    finally:
        if tab is not None:
            tab.close()
        web.close()


def test_open_modal_dialog_is_listed_first_within_element_limit(site):
    def work(tab: Tab):
        obs = tab.observe()
        rend = render_observation(obs)
        assert len(obs["els"]) < 160
        assert 'button "Essential Only"' in rend and 'button "Accept All"' in rend
        assert obs["els"][0]["name"] == "Essential Only" and obs["els"][0].get("in_dialog")
        date_btn = next(e for e in obs["els"] if e["name"] == "28TH DECEMBER")
        covered = tab.covered(f'[data-compass-i="{date_btn["i"]}"]')
        assert "We value your privacy" in covered and covered != "a box"
        tab.act("click", f'[data-compass-i="{obs["els"][0]["i"]}"]')
        obs2 = tab.observe()
        assert not any(e.get("in_dialog") for e in obs2["els"])
        assert tab.covered(f'[data-compass-i="{next(e for e in obs2["els"] if e["name"] == "28TH DECEMBER")["i"]}"]') == ""
    _run(site, "/modal-budget", work)


def test_image_submit_link_with_javascript_href_is_listed_and_clickable(site):
    def work(tab: Tab):
        obs = tab.observe()
        panel_els = [e for e in obs["els"] if e.get("frame") == "PANEL_FRAME"]
        names = [e["name"] for e in panel_els]
        assert "Alpha" in names and "search2" in names and "clear" in names, names
        author = next(e for e in panel_els if e["name"] == "author")
        comment = next(e for e in panel_els if e["name"] == "comment")
        submit = next(e for e in panel_els if e["name"] == "search2")
        tab.act("fill", f'[data-compass-i="{author["i"]}"]', "CAILLEBOTTE")
        tab.act("fill", f'[data-compass-i="{comment["i"]}"]', "Paris Street")
        tab.act("click", f'[data-compass-i="{submit["i"]}"]')
        obs2 = tab.observe()
        assert "Found CAILLEBOTTE: 212 x 276 cm" in obs2["text"]
    _run(site, "/panel-host", work)


def test_new_tab_tracks_own_http_status_for_turned_away(site):
    def work(tab: Tab):
        obs = tab.observe()
        assert tab.status() == 200
        link = next(e for e in obs["els"] if e["name"] == "Open details in a new tab")
        tab.act("click", f'[data-compass-i="{link["i"]}"]')
        assert tab.status() == 429
        obs2 = tab.observe()
        assert "too many" in turned_away(obs2, tab.status()).lower()
        assert turned_away({"text": "", "els": [], "url": "https://example.test/"}, 403)
        tab.act("switch_tab", "", "0")
        assert tab.status() == 200
    _run(site, "/tab-opener", work)


def test_dropdown_button_with_radio_and_checkbox_items_is_choosable(site):
    def work(tab: Tab):
        obs = tab.observe()
        rend = render_observation(obs)
        field_btn = next(e for e in obs["els"] if e["name"] == "--Select--")
        cat_btn = next(e for e in obs["els"] if e["name"] == "--Choose category--")
        assert field_btn.get("list") and cat_btn.get("list")
        assert '(opens a list: choose from it)' in rend
        tab.act("choose", f'[data-compass-i="{field_btn["i"]}"]', "Award Category")
        obs2 = tab.observe()
        cat_btn2 = next(e for e in obs2["els"] if e["name"] == "--Choose category--")
        tab.act("choose", f'[data-compass-i="{cat_btn2["i"]}"]', "Cinematography")
        cat_btn3 = next(e for e in tab.observe()["els"] if e.get("list") and e["name"] != "Award Category")
        tab.act("choose", f'[data-compass-i="{cat_btn3["i"]}"]', "Cinematography")  # ticked already: it stays so
        assert tab.on(lambda t: t.evaluate("() => [...document.querySelectorAll('input[type=checkbox]:checked')].map(e => e.value)")) == ["2"]
        obs3 = tab.observe()
        assert "Field: Award Category | Cat: Cinematography" in obs3["text"]
    _run(site, "/script-dropdown", work)


def test_iframe_at_top_of_long_page_appears_in_rendered_observation(site):
    def work(tab: Tab):
        tab.words = task_words("What is $3,200 from 1984 worth in 2019 dollars?")
        obs = tab.observe()
        amt = next(e for e in obs["els"] if e["name"] == "Amount")
        calc = next(e for e in obs["els"] if e["name"] == "Calculate")
        tab.act("fill", f'[data-compass-i="{amt["i"]}"]', "3,200")
        tab.act("click", f'[data-compass-i="{calc["i"]}"]')
        obs2 = tab.observe()
        rend = render_observation(obs2)
        assert "$7,873.94" in rend
        assert "$7,873.94" in excerpt(tab.state()[1], tab.words, 8000)
    _run(site, "/calc-host", work)


def test_a_plain_opener_that_holds_its_closed_options_is_a_control(site, monkeypatch):
    """A date picker made of a <div> with a script, whose option buttons are hidden inside it until it is clicked."""
    options = "".join(f"<button class='x-datepicker__option'>{y}</button>" for y in (2025, 2024, 2023))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/picker", ("Table", (
        "<h1>Table</h1><div id=year style='cursor:pointer'><span>2026</span><div id=list style='display:none'>" + options + "</div></div>"
        "<script>document.getElementById('year').addEventListener('click', () => { document.getElementById('list').style.display = 'block'; })</script>")))

    def work(tab: Tab):
        year = next(e for e in tab.observe()["els"] if e["name"] == "2026")
        tab.act("click", f'[data-compass-i="{year["i"]}"]')
        els = [e for e in tab.observe()["els"] if e["name"] in ("2025", "2024", "2023")]
        assert len(els) == 3 and not any(e.get("calendar") for e in els)  # entries of the picker: none opens a calendar
        assert not tab._number("#gone", 3)  # drawn again since it was found: no error
    _run(site, "/picker", work)
