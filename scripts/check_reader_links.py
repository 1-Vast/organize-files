"""Check a Markdown entry's direct relative file links to the requested files.

Uses markdown-it-py's CommonMark parser. Only Markdown links to relative file
paths count. Write spaces as %20 or use angle brackets. Fragments are ignored.
"""
import argparse
import os
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit


def linked_files(entry):
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(entry.read_text(encoding="utf-8-sig"))
    paths = set()
    for block in tokens:
        if block.type != "inline":
            continue
        # Image descriptions have their own children rendered as plain alt text.
        for token in block.children or []:
            if token.type != "link_open":
                continue
            try:
                parts = urlsplit(token.attrGet("href"))
            except ValueError:
                continue
            path = unquote(parts.path)
            if parts.scheme or parts.netloc or not path or path.startswith("/") or "\\" in path or Path(path).drive:
                continue
            paths.add(Path(os.path.abspath(entry.parent / path)))
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path, help="Markdown entry, relative to the working directory")
    parser.add_argument("targets", type=Path, nargs="+", help="expected files, relative to the working directory")
    args = parser.parse_args()
    try:
        linked = linked_files(args.entry)
    except ImportError:
        print("CommonMark parser unavailable. Run 'python -m pip install markdown-it-py' "
              "or open the rendered Markdown entry and follow each expected link.", file=sys.stderr)
        return 2
    except (OSError, UnicodeError) as error:
        print(f"Cannot read entry {args.entry}: {error}", file=sys.stderr)
        return 1
    passed = True
    for target in args.targets:
        if not target.is_file():
            print(f"missing file: {target}", file=sys.stderr)
        elif Path(os.path.abspath(target)) not in linked:
            print(f"not linked: {target} (from {args.entry})", file=sys.stderr)
        else:
            continue
        passed = False
    if passed:
        print(f"Verified {len(args.targets)} file link(s) from {args.entry}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
