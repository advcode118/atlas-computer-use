"""The command line options that say which browser to use, shared by ``compass`` and ``compass-mcp``."""
from __future__ import annotations

import argparse
import os

from atlas.compass.pageweb import BrowserChoice


def add_browser_flags(parser: argparse.ArgumentParser) -> None:
    env = os.environ.get
    parser.add_argument("--browser", default=env("COMPASS_BROWSER", ""), metavar="WHICH",
                        help="chrome, msedge, or the address of a running browser with remote debugging, such as http://127.0.0.1:9222 "
                             "(default: Playwright's Chromium, else the Chrome or Edge on this machine)")
    parser.add_argument("--show", action="store_true", help="Show the browser window while it works")
    parser.add_argument("--locale", default=env("COMPASS_LOCALE", "en-GB"), help="Language and region that pages see (default: en-GB)")
    parser.add_argument("--timezone", default=env("COMPASS_TIMEZONE", ""), help="Time zone that pages see, such as America/New_York (default: this machine's)")
    parser.add_argument("--location", default=env("COMPASS_LOCATION", ""), metavar="LAT,LON", help="Location given to pages that ask for it, such as --location=51.5,-0.12")


def browser_from(parser: argparse.ArgumentParser, args: argparse.Namespace) -> BrowserChoice:
    try:
        where = tuple(float(x) for x in args.location.split(",")) if args.location else None
        return BrowserChoice(args.browser, headless=not args.show, locale=args.locale, timezone=args.timezone, location=where)
    except ValueError as exc:
        parser.error(str(exc) if "location" in str(exc) or "browser" in str(exc) else f"--location {args.location!r}: give two numbers, LAT,LON")
