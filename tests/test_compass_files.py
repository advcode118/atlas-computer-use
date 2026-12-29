"""Downloaded and uploaded files: read whatever kind they are, kept only when asked, and used again on a repeat."""
from __future__ import annotations

import http.server
import io
import threading
import time
import zipfile
import zlib

import pytest

from compass.files import file_text, free_path
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


def pdf(*lines: str) -> bytes:
    """A small PDF with compressed text, as every real one has."""
    body = zlib.compress(("BT /F1 12 Tf 20 700 Td 16 TL " + " ".join(f"({x}) Tj T*" for x in lines) + " ET").encode())
    parts = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
             b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
             b"<</Length %d/Filter/FlateDecode>>stream\n" % len(body) + body + b"\nendstream", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n", []
    for i, p in enumerate(parts, 1):
        at.append(len(out))
        out += b"%d 0 obj" % i + p + b"endobj\n"
    table = b"".join(b"%010d 00000 n \n" % a for a in at)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + b"trailer<</Root 1 0 R/Size 6>>\nstartxref\n%d\n%%%%EOF" % len(out)


def office(files: dict[str, str]) -> bytes:
    box = io.BytesIO()
    with zipfile.ZipFile(box, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return box.getvalue()


SHEET = office({"xl/workbook.xml": "<workbook/>", "xl/sharedStrings.xml": "<sst><si><t>Region</t></si><si><r><t>No</t></r><r><t>rth</t></r></si></sst>",
                "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row><c t="s"><v>0</v></c><c t="inlineStr"><is><t>Total</t></is></c></row>'
                                            '<row><c t="s"><v>1</v></c><c><v>815.5</v></c></row></sheetData></worksheet>'})


class Pages(dict):
    """path -> (type, bytes)"""


@pytest.fixture
def site():
    pages = Pages()
    slow, cut = pages.slow, pages.cut = {}, set()  # seconds a file takes to arrive; files that break off

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            kind, data = pages.get(self.path, ("", b""))
            self.send_response(200 if kind else 404)
            self.send_header("Content-Type", kind or "text/plain")
            self.send_header("Content-Length", str(len(data) + (9 if self.path in cut else 0)))
            self.end_headers()
            self.wfile.write(data[:9])
            self.wfile.flush()
            time.sleep(slow.get(self.path, 0))
            self.wfile.write(data[9:])

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pages["url"] = f"http://127.0.0.1:{server.server_port}"  # type: ignore[assignment]
    yield pages
    server.shutdown()
    server.server_close()


def html(body: str) -> tuple[str, bytes]:
    return "text/html", f"<!doctype html><title>Files</title>{body}".encode()


def test_the_text_of_each_kind_of_file():
    assert file_text(b"item,qty\r\nPen,7\r\n") == "item,qty\nPen,7"
    assert file_text("name;ville\nZoé;Orléans".encode("cp1252")) == "name;ville\nZoé;Orléans"
    assert file_text("a\tb".encode("utf-16")) == "a\tb"
    assert "Total due 81.50" in file_text(pdf("Invoice 7", "Total due 81.50")).split("\n")
    assert file_text(SHEET) == "Region\tTotal\nNorth\t815.5"
    assert file_text(office({"word/document.xml": "<d><p><r><t>Dear </t></r><r><t>Ann</t></r></p><p><r><t>Bye</t></r></p></d>"})) == "Dear Ann\nBye"


def test_a_file_that_cannot_be_read_gives_no_text():
    for data in (b"", b"\x89PNG\r\n\x1a\n\x00\x00", b"%PDF-1.4 broken", b"PK\x03\x04 broken", office({"a.txt": "just a zip"}),
                 office({"word/document.xml": "<!DOCTYPE d [<!ENTITY x SYSTEM 'file:///etc/passwd'>]><d><p><r><t>&x;"}),
                 office({"word/document.xml": "x" * 61_000_000})):
        assert file_text(data) == ""


def test_a_file_is_never_written_over(tmp_path):
    (tmp_path / "bill.pdf").write_text("mine")
    assert free_path(tmp_path, "bill.pdf").name == "bill (2).pdf" and free_path(tmp_path, "new.pdf").name == "new.pdf"


def test_a_downloaded_invoice_is_read_kept_and_used_again(tmp_path, site):
    url = site["url"]
    site["/bills"] = html("<a href='/a.pdf' download='a.pdf'>March</a> <a href='/b.pdf' download='b.pdf'>April</a>")
    site["/a.pdf"], site["/b.pdf"] = ("application/pdf", pdf("Invoice", "Total due 81.50")), ("application/pdf", pdf("Invoice", "Total due 92.25"))
    actor = Actor([{"steps": [("click", ("link", "March"), "")], "last": True, "params": {"month": "March"}},
                   {"read": {"answer": "81.50", "evidence": "File | Total due 81.50"}}])
    eng, keep = _eng(tmp_path, actor), tmp_path / "kept"
    say = f"On {url}/bills download the {{}} invoice and tell me the total due"
    first = eng.act(say.format("March"), f"{url}/bills", fallback=False, download_dir=keep)
    again = eng.act(say.format("April"), f"{url}/bills", fallback=False, download_dir=keep)
    plain = eng.act(say.format("April"), f"{url}/bills", fallback=False)
    eng.close()
    assert (first.answer, first.model_calls) == ("81.50", 2)
    assert (again.answer, again.model_calls) == ("92.25", 0) and (plain.answer, plain.model_calls) == ("92.25", 0)
    assert sorted(p.name for p in keep.iterdir()) == ["a.pdf", "b.pdf"]
    assert (keep / "b.pdf").read_bytes() == site["/b.pdf"][1] and again.metadata["downloads"][0]["path"] == str(keep / "b.pdf")
    assert "path" not in plain.metadata["downloads"][0] and "text" not in plain.metadata["downloads"][0]


def test_a_row_far_down_a_long_file_is_shown_to_the_model(tmp_path, site):
    url = site["url"]
    site["/stock"] = html("<p>Our stock list</p>" * 400 + "<a href='/stock.csv' download>Stock list</a>")
    site["/stock.csv"] = ("text/csv", ("part,left\n" + "\n".join(f"Bolt M{i},{i * 3}" for i in range(4000)) + "\nWasher Q7,58\n").encode())
    actor = Actor([{"steps": [("click", ("link", "Stock list"), "")]}, {"done": True, "answer": "58", "evidence": "File | Washer Q7,58", "params": {"part": "Washer Q7"}}])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {url}/stock open the stock list and tell me how many Washer Q7 are left", f"{url}/stock", fallback=False)
    eng.close()
    assert r.answer == "58" and "File | Washer Q7,58" in actor.seen[1] and "File | part,left" in actor.seen[1]


def test_an_address_that_is_itself_a_file(tmp_path, site):
    url = site["url"]
    site["/report.pdf"] = ("application/pdf", pdf("Annual report", "Staff: 412"))
    site["/start"] = html("<p>Hello</p>")
    eng = _eng(tmp_path, Actor([{"done": True, "answer": "412", "evidence": "File | Staff: 412"},
                                {"steps": [("goto", None, f"{url}/report.pdf")]}, {"done": True, "answer": "412", "evidence": "File | Staff: 412"}]))
    r = eng.act(f"On {url}/report.pdf tell me how many staff there are", f"{url}/report.pdf", fallback=False)
    again = eng.act(f"On {url}/report.pdf tell me how many staff there are", f"{url}/report.pdf", fallback=False)
    other = eng.act(f"From {url}/start open the report {url}/report.pdf and tell me the number of staff", f"{url}/start", fallback=False)
    eng.close()
    assert (r.answer, again.answer, again.model_calls, other.answer) == ("412", "412", 0, "412")


def test_a_file_goes_in_through_a_button_that_opens_the_file_box(tmp_path, site):
    url, photo = site["url"], tmp_path / "cat.png"
    photo.write_bytes(b"\x89PNG....")
    site["/up"] = html("<button onclick=f.click()>Choose photo</button><button>Help</button><input id=f type=file hidden onchange=\"o.textContent='Chosen: '+this.files[0].name\"><p id=o></p>")
    asked: list = []
    actor = Actor([{"steps": [("upload", ("button", "Help"), str(photo))]}, {"steps": [("upload", ("button", "Choose photo"), str(photo))]},
                   {"done": True, "answer": "cat.png", "evidence": "Chosen: cat.png"}])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {url}/up choose the photo {photo} and tell me the name it shows", f"{url}/up", commit_approved=True, fallback=False,
                confirm=lambda about: asked.append(about) or True)
    eng.close()
    assert r.answer == "cat.png" and "no file box opened" in actor.seen[1]
    assert [a["why"] for a in asked] == ["disclose a local file"] * 2


def test_a_file_that_takes_a_while_is_waited_for(tmp_path, site):
    url = site["url"]
    site["/slow"] = html("<a href='/r.csv' download>Report</a>")
    site["/r.csv"] = ("text/csv", b"region,total\nNorth,815.50\n")
    site.slow["/r.csv"] = 5
    actor = Actor([{"steps": [("click", ("link", "Report"), "")], "expect": "File | North,{answer}", "answer": "815.50"}])
    eng = _eng(tmp_path, actor)
    for calls in (1, 0):
        r = eng.act(f"On {url}/slow download the report and tell me the total for North", f"{url}/slow", commit_approved=True,
                    fallback=False, download_dir=tmp_path / "keep")
        assert r.answer == "815.50" and r.model_calls == calls and r.metadata["downloads"][0]["size_bytes"] == 26, r.metadata
    eng.close()


def test_a_file_that_breaks_off_is_named_and_not_passed_over(tmp_path, site):
    url = site["url"]
    site["/broken"] = html("<a href='/b.csv' download>Report</a>")
    site["/b.csv"] = ("text/csv", b"region,total\nNorth,815.50\n")
    site.cut.add("/b.csv")
    actor = Actor([{"steps": [("click", ("link", "Report"), "")]}, {"impossible": "the file does not arrive"}])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {url}/broken download the report and tell me the total for North", f"{url}/broken", commit_approved=True, fallback=False)
    assert not r.ok and r.metadata["downloads_missing"] == ["b.csv"] and "downloads" not in r.metadata, r.metadata
    assert 'Download "b.csv" failed' in actor.seen[-1], actor.seen[-1]
    eng.close()


def test_a_tab_opened_only_to_bring_a_file_is_not_waited_for_nor_moved_to(site):
    """The empty tab never loads a page: Compass waited 15 s for it, and then stood in a tab that answers nothing."""
    from atlas.compass.pageweb import Web
    from compass.actions import Tab

    url = site["url"]
    site["/people"] = html("<p>Our people</p><a href='/p.csv' target=_blank>Spreadsheet</a>")
    site["/p.csv"] = ("text/csv", b"name,total\nAnn,31\n")
    web = Web(f"files {url}", fresh=True)
    tab = Tab(web, f"{url}/people")
    try:
        link = next(e["i"] for e in tab.observe()["els"] if e["name"] == "Spreadsheet")
        begun = time.monotonic()
        tab.act("click", f'[data-compass-i="{link}"]')
        assert time.monotonic() - begun < 10
        assert [d["filename"] for d in tab.downloads] == ["p.csv"] and tab.url() == f"{url}/people"
        assert "Ann" in tab.state()[1]  # the file is read all the same
        tab.act("scroll", "", "down")
    finally:
        tab.close()
        web.close()
