#!/usr/bin/env python3
"""Convert  [<img ... alt="X" />](url)text  into  ![X](url)<blank line>text.

Usage: fix_images.py [--dry-run] [--no-backup] DIR_OR_FILE...
"""
import html
import re
import sys
from pathlib import Path

# A link target counts as external if it starts with a URL scheme
# (http:, https:, ftp:, mailto:, data:, ...) or is protocol-relative (//host/...).
# The negative lookahead stops such links matching, so they're left untouched.
LINK_IMG = re.compile(
    r'\s*\[\s*(<img\b[^>]*>)\s*\]\((?!\s*(?:[a-z][a-z0-9+.-]*:|//))([^)\s]*)\)\s*',
    re.I | re.S,
)
ALT = re.compile(r'\balt\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.I)
SRC = re.compile(r'\bsrc\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.I)
EXTERNAL = re.compile(r'^\s*(?:[a-z][a-z0-9+.-]*:|//)', re.I)


def convert(text: str) -> str:
    last_end = -1  # end of the previous converted match

    def repl(m):
        nonlocal last_end
        tag, target = m.group(1), m.group(2)
        a = ALT.search(tag)
        alt = html.unescape((a.group(1) or a.group(2) or "")) if a else ""
        alt = alt.replace("[", r"\[").replace("]", r"\]")
        if not target:
            s = SRC.search(tag)
            target = (s.group(1) or s.group(2)) if s else ""
        if EXTERNAL.match(target):  # empty link target, external src
            return m.group(0)
        lead = "" if (m.start() == 0 or m.start() == last_end) else "\n\n"
        trail = "" if m.end() == len(text) else "\n\n"
        last_end = m.end()
        return f"{lead}![{alt}]({target}){trail}"

    return LINK_IMG.sub(repl, text)


def main(argv):
    dry = "--dry-run" in argv
    backup = "--no-backup" not in argv
    paths = [a for a in argv if not a.startswith("--")]
    if not paths:
        sys.exit(__doc__)
    changed = 0
    for p in map(Path, paths):
        files = [p] if p.is_file() else sorted(p.rglob("*.md"))
        for f in files:
            try:
                src = f.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                print(f"skip (not utf-8): {f}")
                continue
            new = convert(src)
            if new != src:
                changed += 1
                print(("would change: " if dry else "changed: ") + str(f))
                if not dry:
                    if backup:
                        f.with_suffix(f.suffix + ".bak").write_text(src, encoding="utf-8")
                    f.write_text(new, encoding="utf-8")
    print(f"{changed} file(s) {'would be ' if dry else ''}changed")


if __name__ == "__main__":
    main(sys.argv[1:])
