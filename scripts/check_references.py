#!/usr/bin/env python3
"""Fail when the built site holds a cross-reference that did not resolve.

Zensical leaves an autoref such as ``[text][mc_server.module.name]`` whose target
does not exist as literal text and still reports a successful build. This scans
the rendered text of every page under ``site/`` (the source listings excluded,
since they show docstrings verbatim) for such leftovers.

Run via ``make docs``, after the build.
"""

import html
import re
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
SOURCE = re.compile(r'<details class="mkdocstrings-source".*?</details>', re.DOTALL)
TAG = re.compile(r"<[^>]+>")
LEFTOVER = re.compile(r"\]\[[A-Za-z_][\w.]*\]")


def main() -> int:
    problems = 0
    for page in sorted(SITE.rglob("*.html")):
        text = html.unescape(TAG.sub("", SOURCE.sub("", page.read_text(encoding="utf-8"))))
        for match in LEFTOVER.finditer(text):
            line = text[: match.start()].count("\n") + 1
            print(f"{page.relative_to(SITE)}:{line}: unresolved reference {match.group(0)}", file=sys.stderr)
            problems += 1
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
