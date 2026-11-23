"""rt.fill_form takes both the mapped-fields form and the short {selector: value} form the writer prompt documents."""
from atlas import rt


KINDS = {"#kind": ["select", "select-one"], "#agree": ["input", "checkbox"]}


class _Loc:
    def __init__(self, log, sel):
        self.log, self.sel = log, sel
        self.first = self

    def evaluate(self, js, arg=None, timeout=None):
        if arg is not None:  # rt.choose: the enabled option's index
            return {"index": 3, "text": arg}
        return KINDS.get(self.sel, ["input", "text"])

    def select_option(self, label=None, index=None, timeout=None):
        self.log.append(("select", self.sel, label if index is None else index))

    def check(self, timeout=None, force=False):
        self.log.append(("check", self.sel))

    def fill(self, val, timeout=None):
        self.log.append(("fill", self.sel, val))

    def click(self, timeout=None, force=False):
        self.log.append(("click", self.sel))


class _Page:
    def __init__(self):
        self.log, self.url = [], "https://example.test/jobs"

    def locator(self, sel):
        return _Loc(self.log, sel)

    def wait_for_load_state(self, *a, **k):
        pass

    def wait_for_timeout(self, ms):
        pass


def test_short_form_with_submit():
    page = _Page()
    url = rt.fill_form(page, {"#kw": "maths", "#loc": "London"}, "button.search")
    assert page.log == [("fill", "#kw", "maths"), ("fill", "#loc", "London"), ("click", "button.search")]
    assert url == page.url


def test_short_form_without_submit():
    page = _Page()
    rt.fill_form(page, {"#q": "nginx"})
    assert page.log == [("fill", "#q", "nginx")]


def test_mapped_fields_form_unchanged():
    page = _Page()
    fields = {"Keyword": {"selector": "#kw", "type": "text"}}
    rt.fill_form(page, fields, {"Keyword": "maths"}, "#go")
    assert page.log == [("fill", "#kw", "maths"), ("click", "#go")]


def test_mapped_fields_form_with_no_values_only_submits():
    page = _Page()
    rt.fill_form(page, {}, {}, "#go")
    assert page.log == [("click", "#go")]



def test_short_form_on_select_and_checkbox():
    page = _Page()
    rt.fill_form(page, {"#kind": "Full time", "#agree": "yes", "#q": "x"}, submit_sel="#go")
    assert page.log == [("select", "#kind", 3), ("check", "#agree"), ("fill", "#q", "x"), ("click", "#go")]
