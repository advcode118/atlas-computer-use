"""Generate, verify live oracle reachability, and SHA-256 hash the Compass v1 blind benchmark.

Run ONCE before any Compass v1 engine tuning.
Produces:
  - benchmarks/blind_v1/tasks.json (20 sites x 10 tasks = 200 tasks)
  - benchmarks/blind_v1/MANIFEST.sha256 (SHA-256 hash of tasks.json and oracle.py)
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmarks.blind_v1.oracle import fetch_ground_truth  # noqa: E402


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
        assert len(learn_specs) == 5, f"{site_id} must have 5 learn tasks"
        assert len(sib_specs) == 5, f"{site_id} must have 5 sibling tasks"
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

    # 1. NPR Text (dynamic live news headlines)
    add_site(
        "s01_npr", "text.npr.org", "https://text.npr.org/", True,
        [
            (f"On NPR Text (https://text.npr.org/), what is the exact headline of story #{r} on the front page? Return only the headline text.",
             {"kind": "npr_rank", "rank": r})
            for r in (1, 2, 3, 4, 5)
        ],
        [
            ("reworded", "Read the very first top story headline currently listed on NPR's text-only homepage. Give just the headline.", {"kind": "npr_rank", "rank": 1}),
            ("sibling", "On NPR Text (https://text.npr.org/), what is the exact headline of story #6 on the front page? Return only the headline text.", {"kind": "npr_rank", "rank": 6}),
            ("sibling", "On NPR Text (https://text.npr.org/), what is the exact headline of story #7 on the front page? Return only the headline text.", {"kind": "npr_rank", "rank": 7}),
            ("reworded_sibling", "What is the eighth article title shown right now on NPR Text? Output only the title.", {"kind": "npr_rank", "rank": 8}),
            ("reworded_sibling", "Look at NPR Text and return the 9th front-page headline verbatim.", {"kind": "npr_rank", "rank": 9}),
        ],
    )

    # 2. CNN Lite (dynamic live news headlines)
    add_site(
        "s02_cnn", "lite.cnn.com", "https://lite.cnn.com/", True,
        [
            (f"On CNN Lite (https://lite.cnn.com/), what is the exact headline of story #{r} in the list? Return only the headline text.",
             {"kind": "cnn_rank", "rank": r})
            for r in (1, 2, 3, 4, 5)
        ],
        [
            ("reworded", "What is the second headline currently displayed on CNN Lite? Return only the headline.", {"kind": "cnn_rank", "rank": 2}),
            ("sibling", "On CNN Lite (https://lite.cnn.com/), what is the exact headline of story #6 in the list? Return only the headline text.", {"kind": "cnn_rank", "rank": 6}),
            ("sibling", "On CNN Lite (https://lite.cnn.com/), what is the exact headline of story #7 in the list? Return only the headline text.", {"kind": "cnn_rank", "rank": 7}),
            ("reworded_sibling", "Find the 8th story headline on lite.cnn.com right now. Return just the headline text.", {"kind": "cnn_rank", "rank": 8}),
            ("reworded_sibling", "Give me the ninth news headline listed on CNN Lite, verbatim.", {"kind": "cnn_rank", "rank": 9}),
        ],
    )

    # 3. kernel.org (dynamic live Linux kernel release table)
    add_site(
        "s03_kernel", "www.kernel.org", "https://www.kernel.org/", True,
        [
            ("On kernel.org (https://www.kernel.org/), what is the exact kernel version in row #1 of the releases table? Return only the version string.", {"kind": "kernel_row", "row": 1, "field": "version"}),
            ("On kernel.org (https://www.kernel.org/), what is the exact kernel version in row #2 of the releases table? Return only the version string.", {"kind": "kernel_row", "row": 2, "field": "version"}),
            ("On kernel.org (https://www.kernel.org/), what is the exact kernel version in row #3 of the releases table? Return only the version string.", {"kind": "kernel_row", "row": 3, "field": "version"}),
            ("On kernel.org (https://www.kernel.org/), what is the release date (YYYY-MM-DD) in row #1 of the releases table? Return only the date.", {"kind": "kernel_row", "row": 1, "field": "date"}),
            ("On kernel.org (https://www.kernel.org/), what is the release date (YYYY-MM-DD) in row #2 of the releases table? Return only the date.", {"kind": "kernel_row", "row": 2, "field": "date"}),
        ],
        [
            ("reworded", "What is the current stable Linux kernel version shown on row 2 of the kernel.org release table? Reply with only the version.", {"kind": "kernel_row", "row": 2, "field": "version"}),
            ("sibling", "On kernel.org (https://www.kernel.org/), what is the exact kernel version in row #4 of the releases table? Return only the version string.", {"kind": "kernel_row", "row": 4, "field": "version"}),
            ("sibling", "On kernel.org (https://www.kernel.org/), what is the exact kernel version in row #5 of the releases table? Return only the version string.", {"kind": "kernel_row", "row": 5, "field": "version"}),
            ("reworded_sibling", "Check kernel.org's releases table and return the release date (YYYY-MM-DD) for row 3 only.", {"kind": "kernel_row", "row": 3, "field": "date"}),
            ("reworded_sibling", "In the kernel.org releases table, what is the release date (YYYY-MM-DD) of row #4? Output only the date.", {"kind": "kernel_row", "row": 4, "field": "date"}),
        ],
    )

    # 4. Lobsters (dynamic live tech news)
    add_site(
        "s04_lobsters", "lobste.rs", "https://lobste.rs/", True,
        [
            (f"On Lobsters (https://lobste.rs/), what is the exact title of story #{r} on the front page? Return only the title.",
             {"kind": "lobsters_rank", "rank": r})
            for r in (1, 2, 3, 4, 5)
        ],
        [
            ("reworded", "What is the #1 top story title on lobste.rs right now? Give only the title.", {"kind": "lobsters_rank", "rank": 1}),
            ("sibling", "On Lobsters (https://lobste.rs/), what is the exact title of story #6 on the front page? Return only the title.", {"kind": "lobsters_rank", "rank": 6}),
            ("sibling", "On Lobsters (https://lobste.rs/), what is the exact title of story #7 on the front page? Return only the title.", {"kind": "lobsters_rank", "rank": 7}),
            ("reworded_sibling", "Look up the eighth story listed on the Lobsters homepage and return only its title.", {"kind": "lobsters_rank", "rank": 8}),
            ("reworded_sibling", "Return verbatim the title of the 9th entry currently on Lobsters.", {"kind": "lobsters_rank", "rank": 9}),
        ],
    )

    # 5. RubyGems (dynamic package versions)
    add_site(
        "s05_rubygems", "rubygems.org", "https://rubygems.org/", True,
        [
            (f"On RubyGems (https://rubygems.org/), what is the latest released version number of the '{g}' gem? Return only the version number.",
             {"kind": "rubygems_version", "gem": g})
            for g in ("rails", "rspec", "puma", "sinatra", "nokogiri")
        ],
        [
            ("reworded", "Check RubyGems for the current version of the rails gem and reply with just the version string.", {"kind": "rubygems_version", "gem": "rails"}),
            ("sibling", "On RubyGems (https://rubygems.org/), what is the latest released version number of the 'devise' gem? Return only the version number.", {"kind": "rubygems_version", "gem": "devise"}),
            ("sibling", "On RubyGems (https://rubygems.org/), what is the latest released version number of the 'sidekiq' gem? Return only the version number.", {"kind": "rubygems_version", "gem": "sidekiq"}),
            ("reworded_sibling", "What is the newest version of the rubocop gem published on RubyGems? Output only the version.", {"kind": "rubygems_version", "gem": "rubocop"}),
            ("reworded_sibling", "Find the latest version number of the rack gem on rubygems.org. Return only the version.", {"kind": "rubygems_version", "gem": "rack"}),
        ],
    )

    # 6. Homebrew Formulae (dynamic formula versions)
    add_site(
        "s06_brew", "formulae.brew.sh", "https://formulae.brew.sh/", True,
        [
            (f"On Homebrew Formulae (https://formulae.brew.sh/), what is the current stable version of the '{f}' formula? Return only the version string.",
             {"kind": "brew_version", "formula": f})
            for f in ("git", "jq", "ripgrep", "ffmpeg", "curl")
        ],
        [
            ("reworded", "What stable version of the jq formula is listed right now on Homebrew Formulae? Return only the version.", {"kind": "brew_version", "formula": "jq"}),
            ("sibling", "On Homebrew Formulae (https://formulae.brew.sh/), what is the current stable version of the 'wget' formula? Return only the version string.", {"kind": "brew_version", "formula": "wget"}),
            ("sibling", "On Homebrew Formulae (https://formulae.brew.sh/), what is the current stable version of the 'cmake' formula? Return only the version string.", {"kind": "brew_version", "formula": "cmake"}),
            ("reworded_sibling", "Look up the tmux formula on formulae.brew.sh and return its current stable version only.", {"kind": "brew_version", "formula": "tmux"}),
            ("reworded_sibling", "Check Homebrew Formulae for fzf and give just the current stable version number.", {"kind": "brew_version", "formula": "fzf"}),
        ],
    )

    # 7. NuGet Gallery (dynamic .NET package versions)
    add_site(
        "s07_nuget", "www.nuget.org", "https://www.nuget.org/packages", True,
        [
            (f"On NuGet Gallery (https://www.nuget.org/packages), what is the latest version of the '{p}' package? Return only the version number.",
             {"kind": "nuget_version", "package": p})
            for p in ("Newtonsoft.Json", "Serilog", "Dapper", "AutoMapper", "Polly")
        ],
        [
            ("reworded", "Find the newest version of Newtonsoft.Json on NuGet Gallery. Output only the version number.", {"kind": "nuget_version", "package": "Newtonsoft.Json"}),
            ("sibling", "On NuGet Gallery (https://www.nuget.org/packages), what is the latest version of the 'FluentValidation' package? Return only the version number.", {"kind": "nuget_version", "package": "FluentValidation"}),
            ("sibling", "On NuGet Gallery (https://www.nuget.org/packages), what is the latest version of the 'NUnit' package? Return only the version number.", {"kind": "nuget_version", "package": "NUnit"}),
            ("reworded_sibling", "What is the current latest release version of xunit on nuget.org? Reply with only the version.", {"kind": "nuget_version", "package": "xunit"}),
            ("reworded_sibling", "Check NuGet for the latest version of RestSharp and return just the version string.", {"kind": "nuget_version", "package": "RestSharp"}),
        ],
    )

    # 8. Arch Linux Packages (dynamic x86_64 package versions)
    add_site(
        "s08_arch", "archlinux.org", "https://archlinux.org/packages/", True,
        [
            (f"On Arch Linux Packages (https://archlinux.org/packages/), what is the current x86_64 package version (including pkgrel) of '{p}' in the extra/core repository? Return only the version string.",
             {"kind": "arch_version", "package": p, "repo": repo})
            for p, repo in (("git", "extra"), ("curl", "core"), ("vim", "extra"), ("sqlite", "core"), ("python", "core"))
        ],
        [
            ("reworded", "What is the current x86_64 Arch Linux package version (with pkgrel) for curl? Return only the version.", {"kind": "arch_version", "package": "curl", "repo": "core"}),
            ("sibling", "On Arch Linux Packages (https://archlinux.org/packages/), what is the current x86_64 package version (including pkgrel) of 'jq' in the extra/core repository? Return only the version string.", {"kind": "arch_version", "package": "jq", "repo": "extra"}),
            ("sibling", "On Arch Linux Packages (https://archlinux.org/packages/), what is the current x86_64 package version (including pkgrel) of 'tmux' in the extra/core repository? Return only the version string.", {"kind": "arch_version", "package": "tmux", "repo": "extra"}),
            ("reworded_sibling", "Look up the ripgrep package for x86_64 on archlinux.org and return its exact version string only.", {"kind": "arch_version", "package": "ripgrep", "repo": "extra"}),
            ("reworded_sibling", "Check Arch Linux Packages for cmake (x86_64) and output only its current version string.", {"kind": "arch_version", "package": "cmake", "repo": "extra"}),
        ],
    )

    # 9. GitHub Trending (dynamic live trending repos)
    add_site(
        "s09_github_trending", "github.com", "https://github.com/trending", True,
        [
            (f"On GitHub Trending (https://github.com/trending), what is the repository name (in owner/repo format) at rank #{r} today? Return only owner/repo.",
             {"kind": "gh_trending_rank", "rank": r})
            for r in (1, 2, 3, 4, 5)
        ],
        [
            ("reworded", "Which repository is currently #1 on GitHub Trending? Reply only in owner/repo format.", {"kind": "gh_trending_rank", "rank": 1}),
            ("sibling", "On GitHub Trending (https://github.com/trending), what is the repository name (in owner/repo format) at rank #6 today? Return only owner/repo.", {"kind": "gh_trending_rank", "rank": 6}),
            ("sibling", "On GitHub Trending (https://github.com/trending), what is the repository name (in owner/repo format) at rank #7 today? Return only owner/repo.", {"kind": "gh_trending_rank", "rank": 7}),
            ("reworded_sibling", "Give the owner/repo name of the 8th trending repository on github.com/trending right now.", {"kind": "gh_trending_rank", "rank": 8}),
            ("reworded_sibling", "What is the ninth repository listed on GitHub Trending today? Output only owner/repo.", {"kind": "gh_trending_rank", "rank": 9}),
        ],
    )

    # 10. ECB Euro Reference Exchange Rates (dynamic daily FX table)
    ecb_url = "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"
    add_site(
        "s10_ecb", "www.ecb.europa.eu", ecb_url, True,
        [
            (f"On the ECB Euro reference exchange rates page, what is the current spot rate for 1 EUR in {cur}? Return only the numeric rate.",
             {"kind": "ecb_rate", "currency": cur})
            for cur in ("USD", "JPY", "GBP", "CHF", "CAD")
        ],
        [
            ("reworded", "From the European Central Bank's euro reference rates table, what is the latest spot exchange rate for GBP per 1 EUR? Return just the number.", {"kind": "ecb_rate", "currency": "GBP"}),
            ("sibling", "On the ECB Euro reference exchange rates page, what is the current spot rate for 1 EUR in AUD? Return only the numeric rate.", {"kind": "ecb_rate", "currency": "AUD"}),
            ("sibling", "On the ECB Euro reference exchange rates page, what is the current spot rate for 1 EUR in SEK? Return only the numeric rate.", {"kind": "ecb_rate", "currency": "SEK"}),
            ("reworded_sibling", "Check the ECB euro foreign exchange rates table and give the spot rate for NOK (Norwegian krone) only.", {"kind": "ecb_rate", "currency": "NOK"}),
            ("reworded_sibling", "What is 1 EUR worth in PLN according to the ECB reference exchange rates table? Return only the number.", {"kind": "ecb_rate", "currency": "PLN"}),
        ],
    )

    # 11. Python PEPs (reference registry)
    add_site(
        "s11_peps", "peps.python.org", "https://peps.python.org/", False,
        [
            (f"On peps.python.org, what is the exact title of PEP {n} (without the 'PEP {n} –' prefix)? Return only the title.",
             {"kind": "pep_title", "pep": n})
            for n in (8, 20, 484, 572, 634)
        ],
        [
            ("reworded", "What is the official title of Python Enhancement Proposal 484 on peps.python.org? Omit the PEP number prefix.", {"kind": "pep_title", "pep": 484}),
            ("sibling", "On peps.python.org, what is the exact title of PEP 257 (without the 'PEP 257 –' prefix)? Return only the title.", {"kind": "pep_title", "pep": 257}),
            ("sibling", "On peps.python.org, what is the exact title of PEP 518 (without the 'PEP 518 –' prefix)? Return only the title.", {"kind": "pep_title", "pep": 518}),
            ("reworded_sibling", "Look up PEP 621 on peps.python.org and return only its title (without the PEP number).", {"kind": "pep_title", "pep": 621}),
            ("reworded_sibling", "Find the title of PEP 695 on peps.python.org and output only the title text.", {"kind": "pep_title", "pep": 695}),
        ],
    )

    # 12. Git Documentation (developer reference)
    add_site(
        "s12_git_docs", "git-scm.com", "https://git-scm.com/docs", False,
        [
            (f"In the Git reference documentation (https://git-scm.com/docs), what is the official one-line NAME description of `{cmd}`? Return only the description.",
             {"kind": "git_name", "cmd": cmd})
            for cmd in ("git-commit", "git-rebase", "git-stash", "git-bisect", "git-blame")
        ],
        [
            ("reworded", "Check git-scm.com documentation for git-rebase and return its official NAME one-line summary.", {"kind": "git_name", "cmd": "git-rebase"}),
            ("sibling", "In the Git reference documentation (https://git-scm.com/docs), what is the official one-line NAME description of `git-merge`? Return only the description.", {"kind": "git_name", "cmd": "git-merge"}),
            ("sibling", "In the Git reference documentation (https://git-scm.com/docs), what is the official one-line NAME description of `git-reset`? Return only the description.", {"kind": "git_name", "cmd": "git-reset"}),
            ("reworded_sibling", "What does the NAME section of the git-tag man page on git-scm.com say git-tag does? Return only the summary.", {"kind": "git_name", "cmd": "git-tag"}),
            ("reworded_sibling", "Find the NAME one-liner for git-worktree in the Git docs at git-scm.com/docs.", {"kind": "git_name", "cmd": "git-worktree"}),
        ],
    )

    # 13. Linux man-pages (man7.org section 2 syscalls)
    add_site(
        "s13_man7", "man7.org", "https://man7.org/linux/man-pages/dir_section_2.html", False,
        [
            (f"On man7.org Linux man-pages section 2, what is the short NAME description (after the dash) of the `{sc}(2)` syscall? Return only the description.",
             {"kind": "man7_name", "syscall": sc})
            for sc in ("open", "read", "write", "fork", "execve")
        ],
        [
            ("reworded", "Look up fork(2) in the Linux section 2 manual pages on man7.org and return its NAME summary after the hyphen.", {"kind": "man7_name", "syscall": "fork"}),
            ("sibling", "On man7.org Linux man-pages section 2, what is the short NAME description (after the dash) of the `mmap(2)` syscall? Return only the description.", {"kind": "man7_name", "syscall": "mmap"}),
            ("sibling", "On man7.org Linux man-pages section 2, what is the short NAME description (after the dash) of the `socket(2)` syscall? Return only the description.", {"kind": "man7_name", "syscall": "socket"}),
            ("reworded_sibling", "What is the NAME line description of the pipe(2) system call on man7.org? Return only the description text.", {"kind": "man7_name", "syscall": "pipe"}),
            ("reworded_sibling", "In man7.org's section 2 Linux manual pages, what is the brief description of kill(2)?", {"kind": "man7_name", "syscall": "kill"}),
        ],
    )

    # 14. IANA Root Zone TLD Database
    add_site(
        "s14_iana", "www.iana.org", "https://www.iana.org/domains/root/db", False,
        [
            (f"In the IANA Root Zone Database (https://www.iana.org/domains/root/db), who is the TLD Manager for `.{tld}`? Return only the organisation name.",
             {"kind": "iana_manager", "tld": tld})
            for tld in ("com", "org", "uk", "jp", "de")
        ],
        [
            ("reworded", "Which organisation manages the .uk top-level domain according to IANA's Root Zone Database? Reply with only the manager name.", {"kind": "iana_manager", "tld": "uk"}),
            ("sibling", "In the IANA Root Zone Database (https://www.iana.org/domains/root/db), who is the TLD Manager for `.edu`? Return only the organisation name.", {"kind": "iana_manager", "tld": "edu"}),
            ("sibling", "In the IANA Root Zone Database (https://www.iana.org/domains/root/db), who is the TLD Manager for `.gov`? Return only the organisation name.", {"kind": "iana_manager", "tld": "gov"}),
            ("reworded_sibling", "Look up the `.nl` top-level domain on IANA's root zone DB and return its TLD Manager name only.", {"kind": "iana_manager", "tld": "nl"}),
            ("reworded_sibling", "Who is listed as the TLD Manager for `.fr` in the IANA Root Zone Database?", {"kind": "iana_manager", "tld": "fr"}),
        ],
    )

    # 15. Project Gutenberg (ebook catalog)
    add_site(
        "s15_gutenberg", "www.gutenberg.org", "https://www.gutenberg.org/", False,
        [
            (f"On Project Gutenberg (https://www.gutenberg.org/), who is the Author listed for eBook #{eid}? Return only the author's name.",
             {"kind": "gutenberg_author", "ebook_id": eid})
            for eid in (1342, 84, 11, 1661, 2701)
        ],
        [
            ("reworded", "Find the author of Project Gutenberg eBook number 84 and reply with only the author name.", {"kind": "gutenberg_author", "ebook_id": 84}),
            ("sibling", "On Project Gutenberg (https://www.gutenberg.org/), who is the Author listed for eBook #98? Return only the author's name.", {"kind": "gutenberg_author", "ebook_id": 98}),
            ("sibling", "On Project Gutenberg (https://www.gutenberg.org/), who is the Author listed for eBook #74? Return only the author's name.", {"kind": "gutenberg_author", "ebook_id": 74}),
            ("reworded_sibling", "Who wrote eBook #174 according to Project Gutenberg's bibliographic record? Output only the author's name.", {"kind": "gutenberg_author", "ebook_id": 174}),
            ("reworded_sibling", "Check gutenberg.org for eBook 345 and return only the listed author.", {"kind": "gutenberg_author", "ebook_id": 345}),
        ],
    )

    # 16. Go Packages (pkg.go.dev)
    add_site(
        "s16_pkggo", "pkg.go.dev", "https://pkg.go.dev/", False,
        [
            (f"On pkg.go.dev, what is the first sentence of the Overview documentation for the Go standard library package `{pkg}`? Return only that sentence.",
             {"kind": "pkggo_synopsis", "package": pkg})
            for pkg in ("net/http", "encoding/json", "fmt", "os", "sync")
        ],
        [
            ("reworded", "Read the opening Overview sentence for Go's `encoding/json` package on pkg.go.dev and return just that sentence.", {"kind": "pkggo_synopsis", "package": "encoding/json"}),
            ("sibling", "On pkg.go.dev, what is the first sentence of the Overview documentation for the Go standard library package `context`? Return only that sentence.", {"kind": "pkggo_synopsis", "package": "context"}),
            ("sibling", "On pkg.go.dev, what is the first sentence of the Overview documentation for the Go standard library package `strings`? Return only that sentence.", {"kind": "pkggo_synopsis", "package": "strings"}),
            ("reworded_sibling", "What does the very first sentence of the Overview section say for Go's `time` package on pkg.go.dev?", {"kind": "pkggo_synopsis", "package": "time"}),
            ("reworded_sibling", "Look up the `io` package on pkg.go.dev and give the first sentence of its Overview.", {"kind": "pkggo_synopsis", "package": "io"}),
        ],
    )

    # 17. PostgreSQL SQL Commands Documentation
    add_site(
        "s17_postgres", "www.postgresql.org", "https://www.postgresql.org/docs/current/sql-commands.html", False,
        [
            (f"In the current PostgreSQL SQL Commands documentation, what is the short one-line description (after the dash) for the `{cmd}` command? Return only the description.",
             {"kind": "pg_sql_purpose", "slug": slug})
            for cmd, slug in (("SELECT", "select"), ("INSERT", "insert"), ("UPDATE", "update"), ("DELETE", "delete"), ("CREATE TABLE", "createtable"))
        ],
        [
            ("reworded", "What is PostgreSQL's official one-line summary for the SELECT SQL command on its docs page? Return only the summary.", {"kind": "pg_sql_purpose", "slug": "select"}),
            ("sibling", "In the current PostgreSQL SQL Commands documentation, what is the short one-line description (after the dash) for the `DROP TABLE` command? Return only the description.", {"kind": "pg_sql_purpose", "slug": "droptable"}),
            ("sibling", "In the current PostgreSQL SQL Commands documentation, what is the short one-line description (after the dash) for the `ALTER TABLE` command? Return only the description.", {"kind": "pg_sql_purpose", "slug": "altertable"}),
            ("reworded_sibling", "Look up the TRUNCATE command in PostgreSQL's current SQL documentation and return only its short purpose line.", {"kind": "pg_sql_purpose", "slug": "truncate"}),
            ("reworded_sibling", "What does PostgreSQL's SQL docs summarize VACUUM as doing in its Name line?", {"kind": "pg_sql_purpose", "slug": "vacuum"}),
        ],
    )

    # 18. Rust Standard Library Documentation
    add_site(
        "s18_rust_std", "doc.rust-lang.org", "https://doc.rust-lang.org/std/index.html", False,
        [
            (f"In the Rust standard library docs (https://doc.rust-lang.org/std/index.html), what is the first sentence of the module documentation for `std::{mod}`? Return only that sentence.",
             {"kind": "rust_std_summary", "module": mod})
            for mod in ("vec", "collections", "fs", "path", "sync")
        ],
        [
            ("reworded", "What is the opening documentation sentence on the `std::collections` module page at doc.rust-lang.org?", {"kind": "rust_std_summary", "module": "collections"}),
            ("sibling", "In the Rust standard library docs (https://doc.rust-lang.org/std/index.html), what is the first sentence of the module documentation for `std::io`? Return only that sentence.", {"kind": "rust_std_summary", "module": "io"}),
            ("sibling", "In the Rust standard library docs (https://doc.rust-lang.org/std/index.html), what is the first sentence of the module documentation for `std::net`? Return only that sentence.", {"kind": "rust_std_summary", "module": "net"}),
            ("reworded_sibling", "Open the `std::time` module docs on doc.rust-lang.org and return its first sentence only.", {"kind": "rust_std_summary", "module": "time"}),
            ("reworded_sibling", "Give just the first sentence of the `std::env` module documentation in Rust std.", {"kind": "rust_std_summary", "module": "env"}),
        ],
    )

    # 19. SQLite Release History
    add_site(
        "s19_sqlite", "www.sqlite.org", "https://www.sqlite.org/changes.html", False,
        [
            (f"On the SQLite Release History page (https://www.sqlite.org/changes.html), what is the release date (YYYY-MM-DD) of SQLite version {v}? Return only the date.",
             {"kind": "sqlite_release_date", "version": v})
            for v in ("3.45.0", "3.46.0", "3.47.0", "3.48.0", "3.49.0")
        ],
        [
            ("reworded", "When (YYYY-MM-DD) was SQLite 3.46.0 released according to sqlite.org/changes.html? Return only the date.", {"kind": "sqlite_release_date", "version": "3.46.0"}),
            ("sibling", "On the SQLite Release History page (https://www.sqlite.org/changes.html), what is the release date (YYYY-MM-DD) of SQLite version 3.44.0? Return only the date.", {"kind": "sqlite_release_date", "version": "3.44.0"}),
            ("sibling", "On the SQLite Release History page (https://www.sqlite.org/changes.html), what is the release date (YYYY-MM-DD) of SQLite version 3.43.0? Return only the date.", {"kind": "sqlite_release_date", "version": "3.43.0"}),
            ("reworded_sibling", "Look up SQLite version 3.42.0 in the SQLite release log and return its YYYY-MM-DD date only.", {"kind": "sqlite_release_date", "version": "3.42.0"}),
            ("reworded_sibling", "What date (YYYY-MM-DD) was SQLite 3.41.0 released per sqlite.org/changes.html?", {"kind": "sqlite_release_date", "version": "3.41.0"}),
        ],
    )

    # 20. HTTP Working Group Specs
    add_site(
        "s20_httpwg", "httpwg.org", "https://httpwg.org/specs/", False,
        [
            (f"On HTTP Working Group Specifications (https://httpwg.org/specs/), what is the exact specification title for RFC {rfc}? Return only the title.",
             {"kind": "httpwg_rfc_title", "rfc": rfc})
            for rfc in ("9110", "9111", "9112", "9113", "9114")
        ],
        [
            ("reworded", "According to httpwg.org/specs/, what is the title of RFC 9110? Return only the title.", {"kind": "httpwg_rfc_title", "rfc": "9110"}),
            ("sibling", "On HTTP Working Group Specifications (https://httpwg.org/specs/), what is the exact specification title for RFC 9651? Return only the title.", {"kind": "httpwg_rfc_title", "rfc": "9651"}),
            ("sibling", "On HTTP Working Group Specifications (https://httpwg.org/specs/), what is the exact specification title for RFC 9218? Return only the title.", {"kind": "httpwg_rfc_title", "rfc": "9218"}),
            ("reworded_sibling", "Find the exact spec title for RFC 9205 on httpwg.org/specs/ and return only the title.", {"kind": "httpwg_rfc_title", "rfc": "9205"}),
            ("reworded_sibling", "What specification title is listed for RFC 9421 on the HTTP Working Group specs page?", {"kind": "httpwg_rfc_title", "rfc": "9421"}),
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
    manifest = (
        f"{tasks_sha}  tasks.json\n"
        f"{oracle_sha}  oracle.py\n"
    )
    (out_dir / "MANIFEST.sha256").write_text(manifest, encoding="utf-8")
    print(f"SUCCESS: Verified all {len(tasks)} tasks across 20 sites.")
    print(f"tasks.json SHA-256:  {tasks_sha}")
    print(f"oracle.py  SHA-256:  {oracle_sha}")
    for sid, val in sorted(samples.items()):
        print(f"  {sid:20s} -> {val!r}")


if __name__ == "__main__":
    main()
