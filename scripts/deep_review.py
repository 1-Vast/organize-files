"""Capture organization evidence or prepare its still-unreviewed path ledger."""
from __future__ import annotations

import argparse
from collections import defaultdict
import errno
import json
import os
from pathlib import Path
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
if __package__:
    from .check_deep_coverage import FINAL, PHASES, dispositions, read_snapshot_pair, snapshot_paths
    from .tidy_audit import audit, audit_root
    from .workspace_scout import _output_path, inventory
else:
    from check_deep_coverage import FINAL, PHASES, dispositions, read_snapshot_pair, snapshot_paths
    from tidy_audit import audit, audit_root
    from workspace_scout import _output_path, inventory


def publish(output: Path, document: dict, *, readable: bool = False) -> None:
    """Publish only a complete file. A concurrent writer keeps its own result."""
    stream = tempfile.NamedTemporaryFile('w', dir=output.parent, prefix='.deep-review-',
                                         suffix='.partial', encoding='utf-8', delete=False)
    staging = Path(stream.name)
    try:
        with stream:
            json.dump(document, stream, ensure_ascii=False, indent=2 if readable else None)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == 'nt':
            os.rename(staging, output)  # On Windows rename never replaces a destination.
        else:
            try:
                os.link(staging, output)
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS):
                    raise
                raise OSError('Cannot publish a new file atomically here; use an external directory '
                              'whose filesystem permits hard links.') from exc
    finally:
        staging.unlink(missing_ok=True)


def new_output(path: Path, root: Path) -> Path:
    output = _output_path(path, root)
    if os.path.lexists(output):
        raise FileExistsError(f'Output already exists: {output}')
    return output


def capture(root: Path, output: Path, opaque: list[str]) -> dict:
    root = audit_root(root)
    output = new_output(output, root)
    snapshot = inventory(root, tuple(opaque))
    report = audit(root, exclude=tuple(snapshot['opaque']))
    verified = inventory(root, tuple(snapshot['opaque']))
    if (snapshot['entries'] != verified['entries'] or snapshot['directories'] != verified['directories']
            or snapshot['stats']['excluded_counts'] != verified['stats']['excluded_counts']
            or {(e['path'], e['reason']) for e in snapshot['stats']['excluded_paths']}
            != {(e['path'], e['reason']) for e in verified['stats']['excluded_paths']}):
        raise ValueError('Workspace metadata changed during capture; retry when the affected scope is stable.')
    snapshot['consistency_scan_seconds'] = verified['seconds']
    snapshot['tidy_audit'] = report
    publish(output, snapshot)
    return {'output': str(output), 'files': snapshot['stats']['files'],
            'directories': len(snapshot['directories']), 'findings': len(report['findings']),
            'finding_types': report['summary'], 'consistency_scan_seconds': verified['seconds']}


def reviewed_groups(prior: dict, identity: dict, before: dict, after: dict,
                    remaining: dict[str, set], unchanged: set) -> list:
    if prior.get('snapshot_sha256') != identity:
        raise ValueError('Reviewed draft belongs to a different snapshot pair.')
    if not isinstance(prior.get('groups'), list) or any(key in prior for key in PHASES):
        raise ValueError('Expected the grouped draft generated for these snapshots.')
    errors = []
    rows = dispositions(prior, before, after, errors)
    if errors:
        raise ValueError('; '.join(errors))
    for phase in PHASES:
        if set(rows[phase]) - remaining[phase]:
            raise ValueError(f'{phase}: draft includes paths outside this snapshot.')
    keep = []
    for group in prior['groups']:
        phase, status = group['phase'], group.get('disposition')
        if status == 'pending' and not group.get('basis') and not group.get('evidence'):
            continue
        if status in FINAL:
            if not all(isinstance(group.get(k), str) and group[k].strip() for k in ('basis', 'evidence')):
                raise ValueError('A reviewed group requires a basis and evidence.')
            if phase != 'after' and status == 'retained_with_reason' and set(group['paths']) - unchanged:
                raise ValueError('A changed or missing original cannot be retained in place.')
        for side in (PHASES if phase == 'both' else (phase,)):
            remaining[side].difference_update(group['paths'])
        keep.append(group)
    return keep


def draft(before_file: Path, after_file: Path, output: Path, reviewed: Path | None) -> dict:
    before, after, identity = read_snapshot_pair(before_file, after_file)
    if any(before[k] != after[k] for k in ('schema', 'root', 'opaque')):
        raise ValueError('Snapshot roots, scopes and schemas must agree.')
    output = new_output(output, Path(before['root']))
    remaining = {'before': snapshot_paths(before), 'after': snapshot_paths(after)}
    unchanged = {path for path in remaining['before'] & remaining['after']
                 if before['entries'].get(path) == after['entries'].get(path)}
    groups = []
    if reviewed is not None:
        prior = json.loads(reviewed.read_text(encoding='utf-8-sig'))
        groups = reviewed_groups(prior, identity, before, after, remaining, unchanged)
    shared = unchanged & remaining['before'] & remaining['after']
    buckets = defaultdict(list)
    for phase, paths in (('both', shared), ('before', remaining['before'] - shared),
                         ('after', remaining['after'] - shared)):
        for path in sorted(paths):
            buckets[phase, path.rpartition('/')[0]].append(path)
    for (phase, _), paths in buckets.items():
        groups.append({'phase': phase, 'paths': paths, 'disposition': 'pending', 'basis': '', 'evidence': ''})
    publish(output, {'snapshot_sha256': identity, 'groups': groups}, readable=True)
    return {'output': str(output), 'groups': len(groups),
            'unresolved_groups': sum(group.get('disposition') not in FINAL for group in groups)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    acquire = commands.add_parser('capture', help='Save full metadata and tidy audit in one new external file.')
    acquire.add_argument('root', type=Path)
    acquire.add_argument('output', type=Path)
    acquire.add_argument('--opaque', action='append', default=[], help='Protected root-relative prefix; repeatable.')
    prepare = commands.add_parser('draft', help='Group explicit pending paths for review.')
    for name in ('before', 'after', 'output'):
        prepare.add_argument(name, type=Path)
    prepare.add_argument('--reviewed', type=Path, help='Carry reviewed groups from a draft of the exact same inputs.')
    args = parser.parse_args(argv)
    try:
        if args.command == 'capture':
            result = capture(args.root, args.output, args.opaque)
        else:
            result = draft(args.before, args.after, args.output, args.reviewed)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(2, f'deep_review: {exc}\n')
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
