"""Create a new ZIP from a stable evidence directory and verify every file's bytes.

SOURCE remains in place. Empty directories are represented explicitly. ACLs,
timestamps, extended attributes and format-specific semantics require separate
verification if relevant. OUTPUT is published only after complete readback.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import zipfile

if __package__:
    from .organization_ops import _default_protected, _no_links, _parts, _root
    from .tidy_audit import CACHE_DIRS, OPAQUE
    from .workspace_scout import _sensitive
else:
    if __name__ == '__main__':
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    from organization_ops import _default_protected, _no_links, _parts, _root
    from tidy_audit import CACHE_DIRS, OPAQUE
    from workspace_scout import _sensitive

MANAGED = OPAQUE | CACHE_DIRS


def protected_name(name):
    return name.casefold() in MANAGED or _sensitive(name) or _default_protected([name])


def signature(info):
    return (info.st_size, info.st_dev, info.st_ino, info.st_nlink, info.st_mtime_ns)


def inventory(root, protected):
    files, empty = {}, []
    pending = [root]
    while pending:
        folder = pending.pop()
        _no_links(folder)
        children = sorted(folder.iterdir())
        if not children and folder != root:
            empty.append(folder.relative_to(root).as_posix() + '/')
        for path in children:
            name = path.relative_to(root).as_posix()
            if protected_name(path.name) or os.path.normcase(name) in protected:
                raise ValueError('Protected member in source directory')
            if '\\' in path.name:
                raise ValueError('Ambiguous ZIP member name')
            _parts(name)
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError(f'Linked member: {name}')
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                # On Windows descriptor stat and path stat can differ in ctime and mode.
                files[name] = (signature(info), info.st_ctime_ns, info.st_mode)
            else:
                raise ValueError(f'Special or hard-linked member: {name}')
    return files, sorted(empty)


def pack(source: Path, output: Path, protected=()):
    source = source.absolute()
    output = output.absolute()
    if any(protected_name(part) for part in (*source.parts, *output.parts)):
        raise ValueError('Protected source or output path')
    root = _root(str(source))
    _no_links(output)
    parent = _root(str(output.parent))
    if output.resolve().is_relative_to(root):
        raise ValueError('Output must be outside the source and protection boundary')
    _parts(output.name)
    if output.exists():
        raise FileExistsError(output)
    excluded = {os.path.normcase('/'.join(_parts(p))) for p in protected}
    files, empty = inventory(root, excluded)
    hashes = {}
    with tempfile.NamedTemporaryFile(dir=parent, prefix='.pack-evidence-', delete=False) as temp:
        stage = Path(temp.name)
    try:
        with zipfile.ZipFile(stage, 'w', zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for name in empty:
                archive.writestr(name, b'')
            for name, (expected, _, _) in files.items():
                path = root / name
                _no_links(path)
                digest = hashlib.sha256()
                with path.open('rb') as reader:
                    if signature(os.fstat(reader.fileno())) != expected:
                        raise ValueError(f'Source changed: {name}')
                    with archive.open(name, 'w', force_zip64=expected[0] >= zipfile.ZIP64_LIMIT) as writer:
                        for chunk in iter(lambda: reader.read(1 << 20), b''):
                            writer.write(chunk)
                            digest.update(chunk)
                    if signature(os.fstat(reader.fileno())) != expected:
                        raise ValueError(f'Source changed: {name}')
                hashes[name] = digest.hexdigest()

        with zipfile.ZipFile(stage) as archive:
            if archive.namelist() != [*empty, *files]:
                raise ValueError('Archive member list differs from source')
            for name, digest in hashes.items():
                with archive.open(name) as member:
                    if hashlib.file_digest(member, 'sha256').hexdigest() != digest:
                        raise ValueError(f'Archive member did not verify: {name}')
            for name in empty:
                if archive.read(name) != b'':
                    raise ValueError(f'Invalid empty directory: {name}')
        if inventory(root, excluded) != (files, empty):
            raise ValueError('Source tree changed while packing')
        _no_links(output)
        if os.name == 'nt':
            # Windows rename on the same volume fails atomically if output exists.
            os.rename(stage, output)
        else:
            try:
                os.link(stage, output)
            except OSError as exc:
                if exc.errno not in {errno.ENOTSUP, errno.EPERM, errno.ENOSYS}:
                    raise
                raise OSError('Cannot publish exclusively here; choose an authorized output '
                              'directory that supports hard links.') from exc
    finally:
        stage.unlink(missing_ok=True)
    return {'files': len(files), 'bytes': sum(state[0] for state, _, _ in files.values()),
            'empty_directories': empty, 'members': hashes}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--protected', action='append', default=[], metavar='REL',
                        help='Refuse the package if this source-relative member exists (repeatable)')
    args = parser.parse_args(argv)
    try:
        result = pack(args.source, args.output, args.protected)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        parser.exit(2, f'pack_evidence: {exc}\n')
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
