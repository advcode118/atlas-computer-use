"""Positional table cell reads must refuse replay when the table's row count changes."""
from __future__ import annotations

import pytest

from compass.actions import ANSWER_EL_JS, READ_EL_JS, Tab
from atlas.compass.pageweb import Web
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def _schedule_html(years: int) -> str:
    rows = "".join(
        f"<tr><td>Year {y}</td><td>${1000 * y:,.2f}</td><td>${100 * y:,.2f}</td><td>${1100 * y:,.2f}</td></tr>"
        for y in range(1, years + 1)
    )
    return f"<h1>Schedule</h1><table><thead><tr><th>Year</th><th>Start</th><th>Interest</th><th>End</th></tr></thead><tbody>{rows}</tbody><tfoot><tr><td>Summary</td><td>-</td><td>-</td><td>${years * 1200:,.2f}</td></tr></tfoot></table>"


def test_positional_table_cell_refuses_read_when_row_count_changes(shop, page):  # noqa: F811
    page("/sched6", _schedule_html(6))
    page("/sched10", _schedule_html(10))
    web = Web(f"schedule {shop.url}/sched6", commit_approved=False, fresh=True)
    try:
        tab = Tab(web, f"{shop.url}/sched6")
        spec = tab.on(lambda p: p.evaluate(ANSWER_EL_JS, ["$6,600.00", ["ending", "balance", "year"]]))
        assert spec is not None and spec.get("rows") == 6, spec
        assert tab.on(lambda p: p.evaluate(READ_EL_JS, spec)) == "$6,600.00"
        foot = tab.on(lambda p: p.evaluate(ANSWER_EL_JS, ["$7,200.00", ["summary", "total"]]))
        assert foot is not None and "rows" not in foot, foot
        tab.session.go(f"{shop.url}/sched10")
        assert tab.on(lambda p: p.evaluate(READ_EL_JS, spec)) is None
        assert tab.on(lambda p: p.evaluate(READ_EL_JS, foot)) == "$12,000.00"
        tab.close()
    finally:
        web.close()


def test_tfoot_total_and_two_column_labeled_table_still_read_when_row_count_changes(shop, page):  # noqa: F811
    page("/f2", "<table><tbody><tr><td>Alpha</td><td>10</td></tr><tr><td>Rarity</td><td>Exotic</td></tr></tbody></table>")
    page("/f4", "<table><tbody><tr><td>Alpha</td><td>10</td></tr><tr><td>Beta</td><td>20</td></tr><tr><td>Gamma</td><td>30</td></tr><tr><td>Rarity</td><td>Mythic</td></tr></tbody></table>")
    web = Web(f"facts {shop.url}/f2", commit_approved=False, fresh=True)
    try:
        tab = Tab(web, f"{shop.url}/f2")
        spec = tab.on(lambda p: p.evaluate(ANSWER_EL_JS, ["Exotic", ["rarity"]]))
        assert spec is not None and spec.get("label") == "rarity" and "rows" not in spec, spec
        tab.session.go(f"{shop.url}/f4")
        assert tab.on(lambda p: p.evaluate(READ_EL_JS, spec)) == "Mythic"
        tab.close()
    finally:
        web.close()
