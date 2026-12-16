"""Generate, verify live oracle reachability (200/200), and SHA-256 hash blind_v2.

20 fresh public read-only sites with ZERO overlap with blind_v1, v10-v12, or pypi.org dev smoke.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmarks.blind_v2.oracle import fetch_ground_truth  # noqa: E402


def build_tasks() -> list[dict]:
    tasks: list[dict] = []

    def add_site(
        site_id: str,
        site_host: str,
        start_url: str,
        dynamic: bool,
        learn_specs: list[tuple[str, dict]],
        sib_specs: list[tuple[str, str, dict]],
    ) -> None:
        assert len(learn_specs) == 5
        assert len(sib_specs) == 5
        for i, (prompt, oracle) in enumerate(learn_specs, 1):
            tasks.append({
                "id": f"{site_id}_learn_{i}",
                "site_id": site_id,
                "site_host": site_host,
                "start_url": start_url,
                "phase": "learn",
                "kind": "learn",
                "dynamic": dynamic,
                "task": prompt,
                "oracle": oracle,
            })
        for i, (kind, prompt, oracle) in enumerate(sib_specs, 1):
            tasks.append({
                "id": f"{site_id}_sib_{i}",
                "site_id": site_id,
                "site_host": site_host,
                "start_url": start_url,
                "phase": "sibling",
                "kind": kind,
                "dynamic": dynamic,
                "task": prompt,
                "oracle": oracle,
            })

    # 1. Hacker News (dynamic live stories)
    add_site(
        "v2_01_hn", "news.ycombinator.com", "https://news.ycombinator.com/", True,
        [
            (f"On Hacker News (https://news.ycombinator.com/), what is the exact title of story #{r} on the front page? Return only the title.",
             {"kind": "hn_rank", "rank": r})
            for r in (1, 2, 3, 4, 5)
        ],
        [
            ("reworded", "Read the #1 top story title currently on Hacker News and reply with only the title.", {"kind": "hn_rank", "rank": 1}),
            ("sibling", "On Hacker News (https://news.ycombinator.com/), what is the exact title of story #6 on the front page? Return only the title.", {"kind": "hn_rank", "rank": 6}),
            ("sibling", "On Hacker News (https://news.ycombinator.com/), what is the exact title of story #7 on the front page? Return only the title.", {"kind": "hn_rank", "rank": 7}),
            ("reworded_sibling", "What is the eighth story headline currently listed on news.ycombinator.com? Return only the title.", {"kind": "hn_rank", "rank": 8}),
            ("reworded_sibling", "Give verbatim the title of the 9th item on Hacker News right now.", {"kind": "hn_rank", "rank": 9}),
        ],
    )

    # 2. Books to Scrape (multi-page category catalog)
    add_site(
        "v2_02_books", "books.toscrape.com", "https://books.toscrape.com/", False,
        [
            (f"On Books to Scrape (https://books.toscrape.com/), how many total books/results are listed in the '{c}' category? Return only the integer count.",
             {"kind": "books_category_count", "category": c})
            for c in ("Travel", "Mystery", "Historical Fiction", "Classics", "Philosophy")
        ],
        [
            ("reworded", "Check books.toscrape.com and give only the total number of books in the Mystery category.", {"kind": "books_category_count", "category": "Mystery"}),
            ("sibling", "On Books to Scrape (https://books.toscrape.com/), how many total books/results are listed in the 'Romance' category? Return only the integer count.", {"kind": "books_category_count", "category": "Romance"}),
            ("sibling", "On Books to Scrape (https://books.toscrape.com/), how many total books/results are listed in the 'Poetry' category? Return only the integer count.", {"kind": "books_category_count", "category": "Poetry"}),
            ("reworded_sibling", "How many books are in the Horror category on books.toscrape.com? Output only the number.", {"kind": "books_category_count", "category": "Horror"}),
            ("reworded_sibling", "Look up the Science Fiction category on Books to Scrape and return only its total book count.", {"kind": "books_category_count", "category": "Science Fiction"}),
        ],
    )

    # 3. Hackage (dynamic Haskell package versions)
    add_site(
        "v2_03_hackage", "hackage.haskell.org", "https://hackage.haskell.org/packages/", True,
        [
            (f"On Hackage (https://hackage.haskell.org/), what is the latest version of the Haskell package '{p}'? Return only the version number.",
             {"kind": "hackage_version", "package": p})
            for p in ("aeson", "text", "bytestring", "vector", "containers")
        ],
        [
            ("reworded", "What is the current latest version of the aeson package on Hackage? Give only the version.", {"kind": "hackage_version", "package": "aeson"}),
            ("sibling", "On Hackage (https://hackage.haskell.org/), what is the latest version of the Haskell package 'mtl'? Return only the version number.", {"kind": "hackage_version", "package": "mtl"}),
            ("sibling", "On Hackage (https://hackage.haskell.org/), what is the latest version of the Haskell package 'parsec'? Return only the version number.", {"kind": "hackage_version", "package": "parsec"}),
            ("reworded_sibling", "Find the newest version of the lens package on hackage.haskell.org. Output only the version number.", {"kind": "hackage_version", "package": "lens"}),
            ("reworded_sibling", "Check Hackage for the conduit package and return its latest version string only.", {"kind": "hackage_version", "package": "conduit"}),
        ],
    )

    # 4. CRAN (dynamic R package versions)
    add_site(
        "v2_04_cran", "cran.r-project.org", "https://cran.r-project.org/web/packages/", True,
        [
            (f"On CRAN (https://cran.r-project.org/), what is the current Version of the R package '{p}'? Return only the version number.",
             {"kind": "cran_version", "package": p})
            for p in ("ggplot2", "dplyr", "data.table", "tidyr", "shiny")
        ],
        [
            ("reworded", "What version of the R package ggplot2 is currently published on CRAN? Reply with just the version.", {"kind": "cran_version", "package": "ggplot2"}),
            ("sibling", "On CRAN (https://cran.r-project.org/), what is the current Version of the R package 'knitr'? Return only the version number.", {"kind": "cran_version", "package": "knitr"}),
            ("sibling", "On CRAN (https://cran.r-project.org/), what is the current Version of the R package 'stringr'? Return only the version number.", {"kind": "cran_version", "package": "stringr"}),
            ("reworded_sibling", "Look up the lubridate package on cran.r-project.org and return only its current version string.", {"kind": "cran_version", "package": "lubridate"}),
            ("reworded_sibling", "Check CRAN for the jsonlite R package and give only its current version number.", {"kind": "cran_version", "package": "jsonlite"}),
        ],
    )

    # 5. Hex.pm (dynamic Elixir package stable versions)
    add_site(
        "v2_05_hex", "hex.pm", "https://hex.pm/", True,
        [
            (f"On Hex.pm (https://hex.pm/), what is the latest stable version of the Elixir package '{p}'? Return only the version number.",
             {"kind": "hex_version", "package": p})
            for p in ("phoenix", "ecto", "jason", "plug", "tesla")
        ],
        [
            ("reworded", "Find the latest stable release version of phoenix on hex.pm. Output only the version.", {"kind": "hex_version", "package": "phoenix"}),
            ("sibling", "On Hex.pm (https://hex.pm/), what is the latest stable version of the Elixir package 'oban'? Return only the version number.", {"kind": "hex_version", "package": "oban"}),
            ("sibling", "On Hex.pm (https://hex.pm/), what is the latest stable version of the Elixir package 'req'? Return only the version number.", {"kind": "hex_version", "package": "req"}),
            ("reworded_sibling", "What is the newest stable version of the finch package on Hex.pm? Return just the version.", {"kind": "hex_version", "package": "finch"}),
            ("reworded_sibling", "Check hex.pm for broadway and return only its latest stable version string.", {"kind": "hex_version", "package": "broadway"}),
        ],
    )

    # 6. pub.dev (dynamic Dart/Flutter package versions)
    add_site(
        "v2_06_pubdev", "pub.dev", "https://pub.dev/", True,
        [
            (f"On pub.dev (https://pub.dev/), what is the latest stable version of the Dart package '{p}'? Return only the version number.",
             {"kind": "pub_version", "package": p})
            for p in ("http", "provider", "dio", "intl", "path")
        ],
        [
            ("reworded", "What is the current stable version of dio published on pub.dev? Return only the version.", {"kind": "pub_version", "package": "dio"}),
            ("sibling", "On pub.dev (https://pub.dev/), what is the latest stable version of the Dart package 'bloc'? Return only the version number.", {"kind": "pub_version", "package": "bloc"}),
            ("sibling", "On pub.dev (https://pub.dev/), what is the latest stable version of the Dart package 'riverpod'? Return only the version number.", {"kind": "pub_version", "package": "riverpod"}),
            ("reworded_sibling", "Look up go_router on pub.dev and reply with only its latest stable version number.", {"kind": "pub_version", "package": "go_router"}),
            ("reworded_sibling", "Check pub.dev for sqflite and give only its current stable version string.", {"kind": "pub_version", "package": "sqflite"}),
        ],
    )

    # 7. arXiv cs.LG recent (dynamic daily new submissions)
    add_site(
        "v2_07_arxiv", "arxiv.org", "https://arxiv.org/list/cs.LG/recent", True,
        [
            (f"On arXiv cs.LG recent submissions (https://arxiv.org/list/cs.LG/recent), what is the exact title of paper #{r}? Return only the title.",
             {"kind": "arxiv_rank", "rank": r})
            for r in (1, 2, 3, 4, 5)
        ],
        [
            ("reworded", "What is the title of the first paper listed on arxiv.org/list/cs.LG/recent? Output only the title.", {"kind": "arxiv_rank", "rank": 1}),
            ("sibling", "On arXiv cs.LG recent submissions (https://arxiv.org/list/cs.LG/recent), what is the exact title of paper #6? Return only the title.", {"kind": "arxiv_rank", "rank": 6}),
            ("sibling", "On arXiv cs.LG recent submissions (https://arxiv.org/list/cs.LG/recent), what is the exact title of paper #7? Return only the title.", {"kind": "arxiv_rank", "rank": 7}),
            ("reworded_sibling", "Give verbatim the title of the eighth paper on the arXiv cs.LG recent page.", {"kind": "arxiv_rank", "rank": 8}),
            ("reworded_sibling", "Find the 9th paper title on arxiv.org/list/cs.LG/recent and return only the title text.", {"kind": "arxiv_rank", "rank": 9}),
        ],
    )

    # 8. Federal Reserve H.10 FX rates (dynamic live table)
    fed_url = "https://www.federalreserve.gov/releases/h10/current/"
    add_site(
        "v2_08_fed_h10", "www.federalreserve.gov", fed_url, True,
        [
            (f"On the Federal Reserve H.10 Foreign Exchange Rates page, what is the most recent available numeric rate listed for {c}? Return only the number.",
             {"kind": "fed_h10_rate", "country": c})
            for c in ("AUSTRALIA", "BRAZIL", "CANADA", "CHINA", "JAPAN")
        ],
        [
            ("reworded", "From the Federal Reserve H.10 current release table, give the latest available exchange rate number for Japan only.", {"kind": "fed_h10_rate", "country": "JAPAN"}),
            ("sibling", "On the Federal Reserve H.10 Foreign Exchange Rates page, what is the most recent available numeric rate listed for MEXICO? Return only the number.", {"kind": "fed_h10_rate", "country": "MEXICO"}),
            ("sibling", "On the Federal Reserve H.10 Foreign Exchange Rates page, what is the most recent available numeric rate listed for INDIA? Return only the number.", {"kind": "fed_h10_rate", "country": "INDIA"}),
            ("reworded_sibling", "Check the Fed H.10 FX table and return only the latest numeric exchange rate for Switzerland.", {"kind": "fed_h10_rate", "country": "SWITZERLAND"}),
            ("reworded_sibling", "What is the most recent exchange rate number shown for United Kingdom in the Federal Reserve H.10 table?", {"kind": "fed_h10_rate", "country": "UNITED KINGDOM"}),
        ],
    )

    # 9. Python.org Downloads (dynamic releases list)
    add_site(
        "v2_09_python_dl", "www.python.org", "https://www.python.org/downloads/", True,
        [
            (f"On Python.org Downloads (https://www.python.org/downloads/), what is the Release date listed for Python {v}? Return only the date.",
             {"kind": "python_release_date", "version": v})
            for v in ("3.12.0", "3.11.0", "3.10.0", "3.9.0", "3.8.0")
        ],
        [
            ("reworded", "According to python.org/downloads/, on what date was Python 3.12.0 released? Reply with only the date.", {"kind": "python_release_date", "version": "3.12.0"}),
            ("sibling", "On Python.org Downloads (https://www.python.org/downloads/), what is the Release date listed for Python 3.13.0? Return only the date.", {"kind": "python_release_date", "version": "3.13.0"}),
            ("sibling", "On Python.org Downloads (https://www.python.org/downloads/), what is the Release date listed for Python 3.12.1? Return only the date.", {"kind": "python_release_date", "version": "3.12.1"}),
            ("reworded_sibling", "Look up Python 3.11.1 on python.org/downloads/ and return only its release date.", {"kind": "python_release_date", "version": "3.11.1"}),
            ("reworded_sibling", "What release date does python.org/downloads/ show for Python 3.10.1? Output only the date.", {"kind": "python_release_date", "version": "3.10.1"}),
        ],
    )

    # 10. Docs.rs (dynamic Rust crate versions)
    add_site(
        "v2_10_docsrs", "docs.rs", "https://docs.rs/", True,
        [
            (f"On docs.rs (https://docs.rs/), what is the latest documented version of the Rust crate '{c}'? Return only the version number.",
             {"kind": "docsrs_version", "crate": c})
            for c in ("serde", "tokio", "clap", "reqwest", "rand")
        ],
        [
            ("reworded", "What is the newest version of the serde crate shown on docs.rs? Return only the version.", {"kind": "docsrs_version", "crate": "serde"}),
            ("sibling", "On docs.rs (https://docs.rs/), what is the latest documented version of the Rust crate 'anyhow'? Return only the version number.", {"kind": "docsrs_version", "crate": "anyhow"}),
            ("sibling", "On docs.rs (https://docs.rs/), what is the latest documented version of the Rust crate 'thiserror'? Return only the version number.", {"kind": "docsrs_version", "crate": "thiserror"}),
            ("reworded_sibling", "Check docs.rs for the regex crate and give only its latest version string.", {"kind": "docsrs_version", "crate": "regex"}),
            ("reworded_sibling", "Look up the chrono crate on docs.rs and output only its latest version number.", {"kind": "docsrs_version", "crate": "chrono"}),
        ],
    )

    # 11. Python 3 Standard Library Docs
    add_site(
        "v2_11_pydocs", "docs.python.org", "https://docs.python.org/3/library/index.html", False,
        [
            (f"In the Python 3 Standard Library documentation (https://docs.python.org/3/library/index.html), what is the short heading description (after the dash) of the `{m}` module? Return only the description.",
             {"kind": "pydocs_title", "module": m})
            for m in ("json", "pathlib", "heapq", "collections", "itertools")
        ],
        [
            ("reworded", "What is the short description after the em-dash in the title of Python's `pathlib` module documentation? Return only the description.", {"kind": "pydocs_title", "module": "pathlib"}),
            ("sibling", "In the Python 3 Standard Library documentation (https://docs.python.org/3/library/index.html), what is the short heading description (after the dash) of the `functools` module? Return only the description.", {"kind": "pydocs_title", "module": "functools"}),
            ("sibling", "In the Python 3 Standard Library documentation (https://docs.python.org/3/library/index.html), what is the short heading description (after the dash) of the `dataclasses` module? Return only the description.", {"kind": "pydocs_title", "module": "dataclasses"}),
            ("reworded_sibling", "Look up Python's `subprocess` module on docs.python.org and return only its heading subtitle after the dash.", {"kind": "pydocs_title", "module": "subprocess"}),
            ("reworded_sibling", "In the Python 3 library docs, what short description follows `asyncio —` in its page heading?", {"kind": "pydocs_title", "module": "asyncio"}),
        ],
    )

    # 12. MDN HTTP Status Codes
    mdn_url = "https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status"
    add_site(
        "v2_12_mdn_http", "developer.mozilla.org", mdn_url, False,
        [
            (f"On MDN's HTTP response status codes page ({mdn_url}), what is the exact reason phrase for status code {c} (without the number)? Return only the phrase.",
             {"kind": "mdn_status", "code": c})
            for c in (200, 201, 301, 401, 404)
        ],
        [
            ("reworded", "According to MDN's HTTP status reference page, what is the status text for HTTP 404 (omit the digits)?", {"kind": "mdn_status", "code": 404}),
            ("sibling", f"On MDN's HTTP response status codes page ({mdn_url}), what is the exact reason phrase for status code 403 (without the number)? Return only the phrase.", {"kind": "mdn_status", "code": 403}),
            ("sibling", f"On MDN's HTTP response status codes page ({mdn_url}), what is the exact reason phrase for status code 418 (without the number)? Return only the phrase.", {"kind": "mdn_status", "code": 418}),
            ("reworded_sibling", "Check MDN's HTTP status codes list and give only the reason phrase for code 429.", {"kind": "mdn_status", "code": 429}),
            ("reworded_sibling", "What reason phrase does MDN list for HTTP status code 502? Return only the phrase.", {"kind": "mdn_status", "code": 502}),
        ],
    )

    # 13. IETF Datatracker RFC titles
    add_site(
        "v2_13_ietf", "datatracker.ietf.org", "https://datatracker.ietf.org/", False,
        [
            (f"On IETF Datatracker (https://datatracker.ietf.org/), what is the exact title of RFC {r}? Return only the title.",
             {"kind": "ietf_title", "rfc": r})
            for r in (2616, 3986, 4122, 6749, 7519)
        ],
        [
            ("reworded", "Look up RFC 6749 on datatracker.ietf.org and return only its exact document title.", {"kind": "ietf_title", "rfc": 6749}),
            ("sibling", "On IETF Datatracker (https://datatracker.ietf.org/), what is the exact title of RFC 7540? Return only the title.", {"kind": "ietf_title", "rfc": 7540}),
            ("sibling", "On IETF Datatracker (https://datatracker.ietf.org/), what is the exact title of RFC 8446? Return only the title.", {"kind": "ietf_title", "rfc": 8446}),
            ("reworded_sibling", "What is the official title of RFC 9000 on IETF Datatracker? Output only the title.", {"kind": "ietf_title", "rfc": 9000}),
            ("reworded_sibling", "Find the exact title of RFC 9110 on datatracker.ietf.org and return just the title.", {"kind": "ietf_title", "rfc": 9110}),
        ],
    )

    # 14. Unicode Blocks.txt
    uni_url = "https://www.unicode.org/Public/UCD/latest/ucd/Blocks.txt"
    add_site(
        "v2_14_unicode", "www.unicode.org", uni_url, False,
        [
            (f"In Unicode Blocks.txt ({uni_url}), what is the exact hex codepoint range (e.g. 0000..007F) for the '{b}' block? Return only the range.",
             {"kind": "unicode_block", "block": b})
            for b in ("Basic Latin", "Greek and Coptic", "Cyrillic", "Arabic", "Hiragana")
        ],
        [
            ("reworded", "What hex range (start..end) is assigned to the Cyrillic block in Unicode Blocks.txt? Return only the range.", {"kind": "unicode_block", "block": "Cyrillic"}),
            ("sibling", f"In Unicode Blocks.txt ({uni_url}), what is the exact hex codepoint range (e.g. 0000..007F) for the 'Katakana' block? Return only the range.", {"kind": "unicode_block", "block": "Katakana"}),
            ("sibling", f"In Unicode Blocks.txt ({uni_url}), what is the exact hex codepoint range (e.g. 0000..007F) for the 'Emoticons' block? Return only the range.", {"kind": "unicode_block", "block": "Emoticons"}),
            ("reworded_sibling", "Check Unicode Blocks.txt and return only the hex range for the Currency Symbols block.", {"kind": "unicode_block", "block": "Currency Symbols"}),
            ("reworded_sibling", "In Unicode's Blocks.txt file, what is the codepoint range for the Arrows block? Output only the range.", {"kind": "unicode_block", "block": "Arrows"}),
        ],
    )

    # 15. Go Release History
    go_url = "https://go.dev/doc/devel/release"
    add_site(
        "v2_15_go_rel", "go.dev", go_url, False,
        [
            (f"On the Go Release History page ({go_url}), what is the release date (YYYY-MM-DD) of {v}? Return only the date.",
             {"kind": "go_release_date", "version": v})
            for v in ("go1.27.0", "go1.26.0", "go1.25.0", "go1.24.0", "go1.23.0")
        ],
        [
            ("reworded", "When (YYYY-MM-DD) was go1.26.0 released according to go.dev/doc/devel/release? Return only the date.", {"kind": "go_release_date", "version": "go1.26.0"}),
            ("sibling", f"On the Go Release History page ({go_url}), what is the release date (YYYY-MM-DD) of go1.22.0? Return only the date.", {"kind": "go_release_date", "version": "go1.22.0"}),
            ("sibling", f"On the Go Release History page ({go_url}), what is the release date (YYYY-MM-DD) of go1.21.0? Return only the date.", {"kind": "go_release_date", "version": "go1.21.0"}),
            ("reworded_sibling", "Look up go1.26.1 in the Go release history and return only its YYYY-MM-DD release date.", {"kind": "go_release_date", "version": "go1.26.1"}),
            ("reworded_sibling", "What YYYY-MM-DD date was go1.25.1 released per go.dev/doc/devel/release?", {"kind": "go_release_date", "version": "go1.25.1"}),
        ],
    )

    # 16. Quotes to Scrape (multi-page tag navigation)
    q_url = "https://quotes.toscrape.com/"
    add_site(
        "v2_16_quotes", "quotes.toscrape.com", q_url, False,
        [
            (f"On Quotes to Scrape ({q_url}), who is the author of the very first quote shown under the '{tag}' tag? Return only the author's name.",
             {"kind": "quotes_tag_first_author", "tag": tag})
            for tag in ("love", "inspirational", "life", "humor", "books")
        ],
        [
            ("reworded", "On quotes.toscrape.com, who wrote the first quote listed on the inspirational tag page? Return only the author name.", {"kind": "quotes_tag_first_author", "tag": "inspirational"}),
            ("sibling", f"On Quotes to Scrape ({q_url}), who is the author of the very first quote shown under the 'reading' tag? Return only the author's name.", {"kind": "quotes_tag_first_author", "tag": "reading"}),
            ("sibling", f"On Quotes to Scrape ({q_url}), who is the author of the very first quote shown under the 'friendship' tag? Return only the author's name.", {"kind": "quotes_tag_first_author", "tag": "friendship"}),
            ("reworded_sibling", "Check the 'friends' tag on quotes.toscrape.com and give only the author of the first quote.", {"kind": "quotes_tag_first_author", "tag": "friends"}),
            ("reworded_sibling", "Who is listed as the author of the top quote under the 'truth' tag on Quotes to Scrape?", {"kind": "quotes_tag_first_author", "tag": "truth"}),
        ],
    )

    # 17. Node.js Previous Releases
    node_url = "https://nodejs.org/en/about/previous-releases"
    add_site(
        "v2_17_nodejs", "nodejs.org", node_url, False,
        [
            (f"On the Node.js Previous Releases page ({node_url}), what is the Codename for Node.js v{m}? Return only the codename.",
             {"kind": "node_codename", "major": m})
            for m in (24, 22, 20, 18, 16)
        ],
        [
            ("reworded", "What LTS codename does nodejs.org/en/about/previous-releases list for Node.js v20? Reply with only the codename.", {"kind": "node_codename", "major": 20}),
            ("sibling", f"On the Node.js Previous Releases page ({node_url}), what is the Codename for Node.js v14? Return only the codename.", {"kind": "node_codename", "major": 14}),
            ("sibling", f"On the Node.js Previous Releases page ({node_url}), what is the Codename for Node.js v12? Return only the codename.", {"kind": "node_codename", "major": 12}),
            ("reworded_sibling", "Look up Node.js v10 in the Node.js previous releases table and return only its codename.", {"kind": "node_codename", "major": 10}),
            ("reworded_sibling", "What codename was assigned to Node.js v8 on the Node.js previous releases page?", {"kind": "node_codename", "major": 8}),
        ],
    )

    # 18. OpenBSD Manual Pages
    add_site(
        "v2_18_openbsd", "man.openbsd.org", "https://man.openbsd.org/", False,
        [
            (f"On OpenBSD Manual Pages (https://man.openbsd.org/), what is the short NAME description (after the dash) of `{c}(1)`? Return only the description.",
             {"kind": "openbsd_man", "cmd": c})
            for c in ("ls", "grep", "sed", "awk", "tar")
        ],
        [
            ("reworded", "Check man.openbsd.org for grep(1) and return only its brief NAME description.", {"kind": "openbsd_man", "cmd": "grep"}),
            ("sibling", "On OpenBSD Manual Pages (https://man.openbsd.org/), what is the short NAME description (after the dash) of `find(1)`? Return only the description.", {"kind": "openbsd_man", "cmd": "find"}),
            ("sibling", "On OpenBSD Manual Pages (https://man.openbsd.org/), what is the short NAME description (after the dash) of `ssh(1)`? Return only the description.", {"kind": "openbsd_man", "cmd": "ssh"}),
            ("reworded_sibling", "What is the NAME line description of cat(1) on man.openbsd.org? Output only the description.", {"kind": "openbsd_man", "cmd": "cat"}),
            ("reworded_sibling", "Look up wc(1) on OpenBSD Manual Pages and return only its short NAME summary.", {"kind": "openbsd_man", "cmd": "wc"}),
        ],
    )

    # 19. PHP Manual (Array Functions)
    php_url = "https://www.php.net/manual/en/ref.array.php"
    add_site(
        "v2_19_php", "www.php.net", php_url, False,
        [
            (f"In the PHP Manual ({php_url}), what is the one-line description of `{fn}`? Return only the description.",
             {"kind": "php_func_desc", "func": fn})
            for fn in ("array_map", "array_filter", "array_merge", "array_slice", "array_keys")
        ],
        [
            ("reworded", "What does the PHP manual's one-line summary say `array_filter` does? Return only the summary.", {"kind": "php_func_desc", "func": "array_filter"}),
            ("sibling", f"In the PHP Manual ({php_url}), what is the one-line description of `array_values`? Return only the description.", {"kind": "php_func_desc", "func": "array_values"}),
            ("sibling", f"In the PHP Manual ({php_url}), what is the one-line description of `array_push`? Return only the description.", {"kind": "php_func_desc", "func": "array_push"}),
            ("reworded_sibling", "Look up `array_pop` in the PHP manual and reply with only its one-line summary.", {"kind": "php_func_desc", "func": "array_pop"}),
            ("reworded_sibling", "Give the official PHP manual one-line description for `array_reverse`.", {"kind": "php_func_desc", "func": "array_reverse"}),
        ],
    )

    # 20. Scrape This Site Countries (structured directory lookup)
    sts_url = "https://www.scrapethissite.com/pages/simple/"
    add_site(
        "v2_20_countries", "www.scrapethissite.com", sts_url, False,
        [
            (f"On Countries of the World ({sts_url}), what is the Capital listed for {c}? Return only the capital name.",
             {"kind": "country_capital", "country": c})
            for c in ("France", "Japan", "Brazil", "Canada", "Germany")
        ],
        [
            ("reworded", "According to scrapethissite.com/pages/simple/, what is listed as the capital of Japan? Return only the city name.", {"kind": "country_capital", "country": "Japan"}),
            ("sibling", f"On Countries of the World ({sts_url}), what is the Capital listed for Australia? Return only the capital name.", {"kind": "country_capital", "country": "Australia"}),
            ("sibling", f"On Countries of the World ({sts_url}), what is the Capital listed for Norway? Return only the capital name.", {"kind": "country_capital", "country": "Norway"}),
            ("reworded_sibling", "Look up Kenya on scrapethissite.com/pages/simple/ and output only its listed capital.", {"kind": "country_capital", "country": "Kenya"}),
            ("reworded_sibling", "What capital city is listed for Argentina on Countries of the World?", {"kind": "country_capital", "country": "Argentina"}),
        ],
    )

    assert len(tasks) == 200, f"Expected 200 tasks, got {len(tasks)}"
    return tasks


def main() -> None:
    out_dir = Path(__file__).resolve().parent
    tasks = build_tasks()
    page_cache: dict[str, str] = {}
    errors: list[str] = []
    samples: dict[str, str] = {}
    for t in tasks:
        try:
            truth = fetch_ground_truth(t["oracle"], page_cache=page_cache)
            exp = truth.get("expected") or ""
            if not exp:
                errors.append(f"{t['id']}: empty expected value")
            elif t["site_id"] not in samples:
                samples[t["site_id"]] = exp[:80]
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{t['id']}: {type(exc).__name__}: {exc}")

    if errors:
        print(f"ORACLE VERIFICATION FAILED ({len(errors)} errors):")
        for e in errors[:30]:
            print(" ", e)
        sys.exit(1)

    tasks_path = out_dir / "tasks.json"
    tasks_bytes = (json.dumps(tasks, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tasks_path.write_bytes(tasks_bytes)

    oracle_path = out_dir / "oracle.py"
    tasks_sha = hashlib.sha256(tasks_bytes).hexdigest()
    oracle_sha = hashlib.sha256(oracle_path.read_bytes()).hexdigest()
    manifest = f"{tasks_sha}  tasks.json\n{oracle_sha}  oracle.py\n"
    (out_dir / "MANIFEST.sha256").write_text(manifest, encoding="utf-8")
    print(f"SUCCESS: Verified all {len(tasks)} blind_v2 tasks across 20 fresh sites.")
    print(f"tasks.json SHA-256:  {tasks_sha}")
    print(f"oracle.py  SHA-256:  {oracle_sha}")
    for sid, val in sorted(samples.items()):
        print(f"  {sid:20s} -> {val!r}")


if __name__ == "__main__":
    main()
