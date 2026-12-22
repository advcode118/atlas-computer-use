"""What a downloaded file says, as lines of text: plain text and CSV, PDF, Excel and Word. Files come from anywhere, so each
kind has a size limit, nothing in a file is ever run, and a file that cannot be read gives no text instead of an error."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

MOST_BYTES = 25_000_000
MOST_CHARS = 100_000
MOST_PAGES = 80
_UNPACKED = 60_000_000  # a small archive can unpack to a huge one


def file_text(data: bytes) -> str:
    """The text of a file, by what is in it and not by its name."""
    if not data or len(data) > MOST_BYTES:
        return ""
    try:
        if data[:1024].lstrip().startswith(b"%PDF"):
            text = _pdf(data)
        elif data.startswith(b"PK\x03\x04"):
            text = _office(data)
        else:
            text = _plain(data)
    except Exception:  # noqa: BLE001 - damaged, locked, or not what it says it is
        return ""
    lines = (re.sub(r"[ \u00a0]+", " ", x).strip() for x in re.split(r"[\r\n\f\v]+", text[:MOST_CHARS * 2]))
    return "\n".join(x for x in lines if x)[:MOST_CHARS]


def _plain(data: bytes) -> str:
    for mark, code in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(mark):
            return data.decode(code, "replace")
    if b"\x00" in data[:4096]:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")  # what Excel on Windows writes
        odd = sum(c == "\ufffd" or (ord(c) < 32 and c not in "\t\r\n\f\v") for c in text[:4096])
        return "" if odd > 4 else text


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    out, size = [], 0
    for page in PdfReader(io.BytesIO(data)).pages[:MOST_PAGES]:
        out.append(page.extract_text() or "")
        size += len(out[-1])
        if size > MOST_CHARS:
            break
    return "\n".join(out)


def _office(data: bytes) -> str:
    from lxml import etree

    safe = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    local = lambda e: etree.QName(e).localname if isinstance(e.tag, str) else ""  # noqa: E731
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > _UNPACKED:
            return ""
        names = set(z.namelist())
        tree = lambda name: etree.fromstring(z.read(name), safe)  # noqa: E731
        words = lambda e: "".join(t.text or "" for t in e.iter() if local(t) == "t")  # noqa: E731
        if "word/document.xml" in names:
            return "\n".join(words(p) for p in tree("word/document.xml").iter() if local(p) == "p")
        if "xl/workbook.xml" not in names:
            return ""
        shared = [words(s) for s in tree("xl/sharedStrings.xml") if local(s) == "si"] if "xl/sharedStrings.xml" in names else []
        rows = []
        for sheet in sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0])):
            for row in (r for r in tree(sheet).iter() if local(r) == "row"):
                cells = []
                for c in (c for c in row if local(c) == "c"):
                    value = next((v.text or "" for v in c if local(v) == "v"), "")
                    cells.append(shared[int(value)] if c.get("t") == "s" and value else words(c) if c.get("t") == "inlineStr" else value)
                rows.append("\t".join(cells).rstrip())
        return "\n".join(rows)


def free_path(folder: Path, name: str) -> Path:
    """A path for ``name`` in ``folder`` that is not taken: a file that is there already is never written over."""
    path, n = folder / name, 1
    while path.exists():
        n += 1
        path = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
    return path
