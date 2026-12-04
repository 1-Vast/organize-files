"""Check that both workspace snapshots have a disposition for every visible path."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

FINAL = {'resolved', 'retained_with_reason'}
PHASES = ('before', 'after')


def snapshot_paths(snapshot: dict) -> set[str]:
    if snapshot.get('schema') != 1:
        raise ValueError('Unsupported workspace snapshot schema.')
    directories = snapshot.get('directories')
    entries = snapshot.get('entries')
    if not isinstance(directories, list) or not isinstance(entries, dict):
        raise ValueError('Regenerate the full workspace snapshot with directory coverage.')
    stats = snapshot['stats']
    if any(not isinstance(meta, list) or len(meta) != 5 or not all(type(value) is int for value in meta)
           for meta in entries.values()):
        raise ValueError('Snapshot is missing file metadata. Use --snapshot-out.')
    paths = set(directories) | entries.keys()
    if (stats['files'] != len(entries) or stats['visited_directories'] != len(directories) + 1
            or len(paths) != len(directories) + len(entries)):
        raise ValueError('Snapshot path counts disagree with its inventory.')
    return paths


def dispositions(ledger: dict, before: dict, after: dict, errors: list[str]) -> dict:
    """Expand only explicitly named members. Keep the original per-phase ledger format."""
    records = {}
    for phase in PHASES:
        rows = ledger.get(phase, {} if 'groups' in ledger else None)
        if not isinstance(rows, dict):
            errors.append(f'{phase}: expected a path-to-disposition object.')
            rows = {}
        records[phase] = dict(rows)
    groups = ledger.get('groups', [])
    if not isinstance(groups, list):
        errors.append('groups: expected a list.')
        return records
    for i, group in enumerate(groups):
        phase = group.get('phase') if isinstance(group, dict) else None
        if phase not in (*PHASES, 'both'):
            errors.append(f'groups[{i}]: expected before, after or both.')
            continue
        members = group.get('paths')
        if not isinstance(members, list) or not members or not all(isinstance(p, str) and p for p in members):
            errors.append(f'groups[{i}]: expected a non-empty list of explicit paths.')
            continue
        for path in members:
            if phase == 'both' and before['entries'].get(path) != after['entries'].get(path):
                errors.append(f'both: changed file needs separate dispositions: {path}')
            for side in (PHASES if phase == 'both' else (phase,)):
                if path in records[side]:
                    errors.append(f'{side}: duplicate disposition for {path}')
                else:
                    records[side][path] = group
    return records


def read_snapshot_pair(before_file: Path, after_file: Path) -> tuple[dict, dict, dict]:
    snapshots, identity = [], {}
    for phase, path in zip(PHASES, (before_file, after_file)):
        raw = path.read_bytes()
        snapshots.append(json.loads(raw.decode('utf-8-sig')))
        identity[phase] = hashlib.sha256(raw).hexdigest()
    return snapshots[0], snapshots[1], identity


def check(before: dict, after: dict, ledger: dict, *, snapshot_sha256: dict | None = None) -> list[str]:
    if 'snapshot_sha256' in ledger and (snapshot_sha256 is None or ledger['snapshot_sha256'] != snapshot_sha256):
        return ['Ledger snapshot hashes do not match the exact input files.']
    if any(before[key] != after[key] for key in ('schema', 'root', 'opaque')):
        return ['Snapshots must use the same schema, root and opaque prefixes.']

    try:
        expected_paths = {phase: snapshot_paths(snapshot) for phase, snapshot in zip(PHASES, (before, after))}
    except (KeyError, TypeError, ValueError) as exc:
        return [str(exc)]
    errors = []
    rows = dispositions(ledger, before, after, errors)
    for phase in PHASES:
        expected, actual = expected_paths[phase], rows[phase]
        for path in sorted(expected - actual.keys()):
            errors.append(f'{phase}: missing {path}')
        for path in sorted(actual.keys() - expected):
            errors.append(f'{phase}: unlisted in snapshot {path}')
        for path, item in actual.items():
            if path not in expected:
                continue
            if not isinstance(item, dict):
                errors.append(f'{phase}: invalid record for {path}')
                continue
            status = item.get('disposition')
            if not isinstance(status, str) or status not in FINAL:
                errors.append(f'{phase}: unresolved {path}')
            if phase == 'before' and status == 'retained_with_reason':
                if path not in expected_paths['after'] or (path in before['entries']) != (path in after['entries']):
                    errors.append(f'before: retained path missing or changed type after organization: {path}')
                elif before['entries'].get(path) != after['entries'].get(path):
                    errors.append(f'before: retained file metadata changed: {path}')
            for field in ('basis', 'evidence'):
                value = item.get(field)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f'{phase}: missing {field} for {path}')
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('before', 'after', 'ledger'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    try:
        before, after, identity = read_snapshot_pair(args.before, args.after)
        ledger = json.loads(args.ledger.read_text(encoding='utf-8-sig'))
        errors = check(before, after, ledger, snapshot_sha256=identity)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.exit(2, f'check_deep_coverage: {error}\n')
    if errors:
        print('\n'.join(errors))
        return 1
    print('Visible path dispositions verified. Content and exclusions require separate review.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
