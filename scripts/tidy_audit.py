"""Read-only tidiness audit: naming, layout and redundancy findings for a folder tree.

Lists what a perfectionist reviewer would flag (junk and caches, empty or
pointless folders, exact duplicates, copy/version markers, vague names, mixed
sibling naming styles, unpadded numbering, non-ISO dates, crowded folders) and
can print a compact tree for before/after review. Nothing is modified. Findings
are candidates: a justified exception is acceptable, a silent one is not.
Managed or IDE subtrees (.git, virtual environments, node_modules, .idea, ...)
are listed as opaque and never descended into.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

if __package__:
    from .workspace_scout import MANAGED, _sensitive, checked_root
else:
    if __name__ == '__main__':
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    from workspace_scout import MANAGED, _sensitive, checked_root

CACHE_DIRS = frozenset({'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache',
                        '.ipynb_checkpoints'})
OPAQUE = (MANAGED | {'.conda', '.idea', '.vscode', 'site-packages'}) - CACHE_DIRS
JUNK_FILES = frozenset({'thumbs.db', 'ehthumbs.db', 'desktop.ini', '.ds_store'})
CONVENTIONAL = re.compile(
    r'^(readme|license|licence|changelog|contributing|notice|authors|makefile|dockerfile|'
    r'skill|agents|claude|memory|requirements|setup|pyproject|package|package-lock|'
    r'environment|main|__init__|__main__|conftest|index)(\.[\w.-]+)?$', re.I)
COPY = re.compile(r'(\(\d+\)$|^copy of |[ _-]copy\d*$| - copy$|副本)', re.I)
VERSION = re.compile(r'(^|[ _.-])(final|new|old|latest|bak|backup|orig|draft|v\d+(\.\d+)*)(?=$|[ _.-])'
                     r'|最终|最新|终版|定稿|修改版|旧版|备份', re.I)
VAGUE = re.compile(r'^((demo|test|untitled|sample|example|新建文件夹|未命名|新建文本文档)[ _-]?\d+'
                   r'|untitled|misc|other|others|stuff|temp|tmp|file|files|new ?folder|'
                   r'新建文件夹|未命名|杂项|其他|临时)$', re.I)
LOOSE_DATE = re.compile(r'(?<!\d)((?:19|20)\d{2})([._/ -]?)(\d{1,2})\2(\d{1,2})(?!\d)')
NUMBER_PREFIX = re.compile(r'^(\d+)[ _.-]')
FORMAT_DIRS = frozenset({'doc', 'docx', 'pdf', 'pdfs', 'png', 'jpg', 'jpeg', 'img', 'imgs', 'xls', 'xlsx',
                         'csv', 'ppt', 'pptx', 'txt', 'word', 'excel', 'zip', 'rar', 'mp4', 'py'})


def style(stem: str) -> str | None:
    """Naming style of a stem; None for neutral one-word names that fit any style."""
    if ' ' in stem:
        return 'spaces'
    core = stem.lstrip('_.')
    has_dash, has_under = '-' in core, '_' in core
    upper = any(c.isupper() for c in core)
    if has_dash and has_under:
        return 'mixed separators'
    if has_dash:
        return 'kebab-case' if not upper else 'Mixed-Kebab'
    if has_under:
        return 'snake_case' if not upper else 'Mixed_Snake'
    if upper and any(c.isupper() for c in core[1:]) and any(c.islower() for c in core):
        return 'CamelCase'
    return None


def split_name(entry: Path | str, is_dir: bool | None = None) -> tuple[str, str]:
    if is_dir is None:
        entry = Path(entry)
        is_dir = entry.is_dir()
    name = entry.name if isinstance(entry, Path) else entry
    if is_dir:
        return name, ''
    stem, dot, ext = name.rpartition('.')
    return (stem, '.' + ext) if dot and stem else (name, '')


def children(folder: Path, prefix: str, skip: set[str]) -> tuple[list[tuple[str, os.stat_result]], int]:
    entries = []
    total = 0
    with os.scandir(folder) as scan:
        for item in scan:
            total += 1
            if (not _sensitive(item.name) and not item.name.casefold().endswith(('.pem', '.key'))
                    and os.path.normcase(prefix + item.name) not in skip):
                entries.append((item.name, item.stat(follow_symlinks=False)))
    return entries, total


def linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def audit_root(root: Path) -> Path:
    root = checked_root(root)
    if any(part.casefold() in OPAQUE | CACHE_DIRS or part.casefold().endswith(('.pem', '.key'))
           for part in root.parts):
        raise ValueError(f'Protected tree root: {root}')
    return root


def tree_level(entries: list[tuple[str, os.stat_result]], limit: int) -> tuple[list[tuple[str, bool]], int]:
    ordered = sorted(entries, key=lambda item: (stat.S_ISREG(item[1].st_mode), item[0].casefold()))
    shown = [(name, stat.S_ISDIR(info.st_mode) and not linked(info)) for name, info in ordered[:limit]]
    return shown, len(ordered) - len(shown)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def duplicate_candidates(paths: list[Path], size: int, on_unreadable=None) -> list[Path]:
    """Exclude large equal-size files with different ends before full hashing."""
    if size < 1 << 20:
        return paths
    groups: dict[bytes, list[Path]] = defaultdict(list)
    sample_bytes = 4096
    for path in paths:
        try:
            with path.open('rb') as handle:
                head = handle.read(sample_bytes)
                if handle.seek(-sample_bytes, os.SEEK_END) != size - sample_bytes:
                    raise OSError('file size changed during duplicate check')
                tail = handle.read(sample_bytes)
                if len(head) != sample_bytes or len(tail) != sample_bytes:
                    raise OSError('short read during duplicate check')
        except OSError as exc:
            if on_unreadable is None:
                raise
            on_unreadable(path, exc)
            continue
        groups[hashlib.sha256(head + tail).digest()].append(path)
    return [path for group in groups.values() if len(group) > 1 for path in group]


def audit(root: Path, max_items: int = 15, max_root_files: int = 5, max_depth: int = 5,
          exclude: tuple[str, ...] = (), *, tree_limit: int | None = None) -> dict:
    root = audit_root(root)
    findings: list[dict] = []
    opaque: list[str] = []
    files_by_size: dict[int, list[Path]] = defaultdict(list)
    project_styles: dict[str, dict[str, str]] = defaultdict(dict)
    counts = {'files': 0, 'dirs': 0, 'bytes': 0}
    skip = {os.path.normcase(e.strip('/')) for e in exclude}
    # Keep just the visible portion for --tree. A pending level can also be unreadable.
    levels = {root: None} if tree_limit is not None else {}

    def rel(path: Path) -> str:
        return path.relative_to(root).as_posix() or '.'

    def add(kind: str, path: Path, hint: str) -> None:
        findings.append({'kind': kind, 'path': rel(path), 'hint': hint})

    def walk(folder: Path, depth: int, prefix: str = '') -> None:
        try:
            entries, total = children(folder, prefix, skip)
            if folder in levels:
                level = tree_level(entries, tree_limit)
                levels[folder] = level
                for name, is_directory in level[0]:
                    if is_directory and name.casefold() not in OPAQUE | CACHE_DIRS:
                        levels[folder / name] = None
            entries.sort(key=lambda item: item[0].casefold())
        except OSError as exc:
            add('unreadable', folder, str(exc))
            return
        if folder != root and total == 0:
            add('empty dir', folder, 'remove unless a tool requires it')
        if folder != root and total == len(entries) == 1:
            name, info = entries[0]
            if stat.S_ISDIR(info.st_mode) and not linked(info) and name.casefold() not in OPAQUE | CACHE_DIRS:
                add('single-child chain', folder, f'only contains {name}/; flatten one level')
        if len(entries) > max_items and len({re.sub(r'\d+', '#', name) for name, _ in entries}) != 1:
            add('crowded', folder, f'{len(entries)} entries > {max_items}; group by purpose')
        if folder == root:
            loose = [name for name, info in entries if stat.S_ISREG(info.st_mode) and not linked(info)
                     and not CONVENTIONAL.match(name) and not name.startswith('.')]
            if len(loose) > max_root_files:
                add('root clutter', folder, f'{len(loose)} loose files at root > {max_root_files}')
        styles: dict[str, dict[str, list[str]]] = {'dir': defaultdict(list), 'file': defaultdict(list)}
        widths: dict[int, list[str]] = defaultdict(list)
        for name, info in entries:
            entry = folder / name
            if linked(info):
                add('link', entry, 'links are not followed')
                continue
            is_dir = stat.S_ISDIR(info.st_mode)
            if is_dir:
                if name.casefold() in OPAQUE:
                    opaque.append(prefix + name)
                    continue
                if name.casefold() in CACHE_DIRS:
                    add('cache', entry, 'regenerable cache; delete')
                    continue
            elif not stat.S_ISREG(info.st_mode):
                add('special', entry, 'special files are not opened')
                continue
            elif name.casefold() in JUNK_FILES or name.startswith('~$'):
                add('junk', entry, 'OS/editor leftover; delete')
                continue
            elif name.endswith(('.pyc', '.pyo')):
                add('cache', entry, 'compiled cache; delete')
                continue
            stem, ext = split_name(name, is_dir)
            if name != name.strip() or '  ' in name:
                add('whitespace', entry, 'leading/trailing/double spaces')
            if COPY.search(stem):
                add('copy marker', entry, 'compare with the original; keep one')
            if VERSION.search(stem):
                add('version marker', entry, 'keep one current version; fold or delete superseded ones')
            if is_dir and name.casefold() in FORMAT_DIRS:
                add('format-named dir', entry, 'group by purpose, not by file type')
            if VAGUE.match(stem):
                add('vague name', entry, 'name it after its content or purpose')
            if ext and ext != ext.lower():
                add('extension case', entry, f'use {ext.lower()}')
            for m in LOOSE_DATE.finditer(stem):
                if m.group(2) not in ('-', '') or len(m.group(3)) < 2 or len(m.group(4)) < 2:
                    add('date format', entry, f'"{m.group(0)}" -> YYYY-MM-DD')
            numbered = NUMBER_PREFIX.match(name)
            if numbered:
                widths[len(numbered.group(1))].append(name)
            if not name.startswith('.') and not CONVENTIONAL.match(name):
                found = style(stem)
                if found:
                    styles['dir' if is_dir else 'file'][found].append(name)
                    relative = prefix + name
                    project_styles[found].setdefault(re.sub(r'\d+', '#', relative), relative)
            if is_dir:
                counts['dirs'] += 1
                walk(entry, depth + 1, prefix + name + '/')
            else:
                counts['files'] += 1
                size = info.st_size
                counts['bytes'] += size
                if depth + 1 > max_depth:
                    add('deep', entry, f'depth {depth + 1} > {max_depth}')
                if size:
                    files_by_size[size].append(entry)
        for kind, groups in styles.items():
            if len(groups) > 1:
                detail = '; '.join(f'{s}: {", ".join(n[:3])}{" ..." if len(n) > 3 else ""}'
                                   for s, n in sorted(groups.items()))
                add('mixed naming', folder, f'{kind} names mix {detail}')
        if len(widths) > 1:
            add('unpadded numbering', folder, 'numeric prefixes differ in width; zero-pad them')

    walk(root, 0)
    if len(project_styles) > 1:
        main_style = max(project_styles, key=lambda k: len(project_styles[k]))
        for other, names in sorted(project_styles.items()):
            if other != main_style:
                sample = sorted(names.values())
                findings.append({'kind': 'off-style name', 'path': sample[0],
                                 'hint': f'project mostly {main_style} ({len(project_styles[main_style])}); '
                                         f'{len(sample)} {other} name(s): '
                                         + ', '.join(sample[:4]) + (' ...' if len(sample) > 4 else '')})
    def unreadable_candidate(path, exc):
        add('unreadable', path, f'duplicate check incomplete: {exc}')

    for size, paths in files_by_size.items():
        if len(paths) < 2:
            continue
        by_hash: dict[str, list[Path]] = defaultdict(list)
        for path in duplicate_candidates(paths, size, unreadable_candidate):
            try:
                digest = sha256(path)
                if path.stat().st_size != size:
                    raise OSError('file size changed during duplicate check')
            except OSError as exc:
                unreadable_candidate(path, exc)
                continue
            by_hash[digest].append(path)
        for digest, same in by_hash.items():
            if len(same) > 1:
                findings.append({'kind': 'duplicate', 'path': rel(same[0]),
                                 'hint': f'identical ({size} B, sha256 {digest[:12]}) to '
                                         + ', '.join(rel(p) for p in same[1:])})
    findings.sort(key=lambda f: (f['kind'], f['path']))
    summary: dict[str, int] = defaultdict(int)
    for index, item in enumerate(findings, 1):
        item['id'] = f'finding:{index}'
        summary[item['kind']] += 1
    result = {'root': str(root), 'counts': counts, 'summary': dict(sorted(summary.items())),
              'findings': findings, 'opaque': opaque}
    if tree_limit is not None:
        result['tree'] = render_tree(root, levels.get)
    return result


def render_tree(root: Path, get_level) -> list[str]:
    lines = [root.name + '/']

    def walk(folder: Path, prefix: str) -> None:
        level = get_level(folder)
        if level is None:
            lines.append(f'{prefix}└── [unreadable]')
            return
        shown, remaining = level
        for index, (name, is_directory) in enumerate(shown):
            last = index == len(shown) - 1 and not remaining
            branch, child = ('└── ', '    ') if last else ('├── ', '│   ')
            if is_directory:
                if name.casefold() in OPAQUE | CACHE_DIRS:
                    lines.append(f'{prefix}{branch}{name}/  [not expanded]')
                    continue
                lines.append(f'{prefix}{branch}{name}/')
                walk(folder / name, prefix + child)
            else:
                lines.append(f'{prefix}{branch}{name}')
        if remaining:
            lines.append(f'{prefix}└── ... {remaining} more')

    walk(root, '')
    return lines


def tree(root: Path, max_entries: int = 25, exclude: tuple[str, ...] = ()) -> list[str]:
    root = audit_root(root)
    skip = {os.path.normcase(e.strip('/')) for e in exclude}

    def read_level(folder: Path):
        prefix = folder.relative_to(root).as_posix() + '/' if folder != root else ''
        try:
            entries, _ = children(folder, prefix, skip)
        except OSError:
            return None
        return tree_level(entries, max_entries)

    return render_tree(root, read_level)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('root', type=Path)
    parser.add_argument('--json', action='store_true', help='print the full result as JSON')
    parser.add_argument('--tree', action='store_true', help='print a compact tree first')
    parser.add_argument('--summary-only', action='store_true',
                        help='omit individual findings from the output')
    parser.add_argument('--exclude', action='append', default=[],
                        help='root-relative path to skip (repeatable), e.g. a frozen archive')
    parser.add_argument('--max-items', type=int, default=15)
    parser.add_argument('--max-root-files', type=int, default=5)
    parser.add_argument('--max-depth', type=int, default=5)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    result = audit(args.root, args.max_items, args.max_root_files, args.max_depth, tuple(args.exclude),
                   tree_limit=25 if args.tree and not args.json else None)
    if args.json:
        if args.summary_only:
            result = {**result, 'finding_count': len(result['findings'])}
            del result['findings']
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.tree:
        print('\n'.join(result['tree']), end='\n\n')
    c = result['counts']
    print(f"{result['root']}: {c['files']} files, {c['dirs']} dirs, {c['bytes']:,} bytes; "
          f"{len(result['findings'])} findings")
    for kind, n in result['summary'].items():
        print(f'  {kind}: {n}')
    if not args.summary_only:
        for item in result['findings']:
            print(f"- [{item['kind']}] {item['path']}: {item['hint']}")
    if result['opaque']:
        print('opaque (not descended): ' + ', '.join(result['opaque']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
