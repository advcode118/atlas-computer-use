"""On a page with more controls than can be listed, the checkbox that the task names is one of those that are."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.mark.parametrize("box", ["<label><input type=checkbox name=c{n}>{name}</label>", "<input type=checkbox id=c{n}><label for=c{n}>{name}</label>"], ids=["in its label", "beside its label"])
def test_the_filter_the_task_names_can_be_ticked(tmp_path, site, monkeypatch, box):  # noqa: F811
    names = [*(f"Kind {n}" for n in range(63)), *(f"{n}th century" for n in range(20, 3, -1))]
    shown = "".join(f"<p>{box.format(n=n, name=name)}</p>" for n, name in enumerate(names))
    links = "".join(f"<p><a href=/work/{n}>Work {n}</a></p>" for n in range(120))
    say = "<script>document.addEventListener('change',e=>{out.textContent='Filter: '+(e.target.labels[0].innerText)})</script>"
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/works", ("Works", f"<h1>Works</h1><p id=out></p>{links}{shown}{say}"))
    eng, actor = _eng(tmp_path, [{"steps": [("check", ("checkbox", "15th century"), "on")]}, {"done": True, "answer": "15th century", "evidence": "Filter: 15th century"}])
    r = _go(eng, site, "tick the 15th century filter and say which filter is set", "/works")
    assert r.answer == "15th century" and 'checkbox "15th century"' in actor.seen[0], (r.reason, actor.seen[0][-300:])
    eng.close()
