import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from check_deep_coverage import check
from workspace_scout import inventory


def test_coverage_checks_original_and_final_nested_paths(tmp_path):
    root = tmp_path / 'project'
    nested = root / 'reports' / 'old' / 'run'
    nested.mkdir(parents=True)
    (nested / 'detail.md').write_text('A different protocol.', encoding='utf-8')
    (nested / 'empty').mkdir()
    (root / 'sealed').mkdir()
    (root / 'sealed' / 'hidden.md').write_text('protected', encoding='utf-8')
    before = inventory(root)

    (root / 'reports' / 'old').rename(root / 'reports' / 'adopted')
    after = inventory(root)
    record = {'disposition': 'resolved', 'basis': 'Report protocol and run layout',
              'evidence': 'Verified in reports/adopted/run'}
    ledger = {
        phase: {path: record for path in (*snapshot['entries'], *snapshot['directories'])}
        for phase, snapshot in (('before', before), ('after', after))
    }
    assert 'sealed' not in ledger['before']
    assert check(before, after, ledger) == []

    del ledger['before']['reports/old/run/detail.md']
    del ledger['after']['reports/adopted/run/empty']
    ledger['after']['reports/adopted/run/detail.md'] = {**record, 'disposition': 'blocked'}
    assert check(before, after, ledger) == [
        'before: missing reports/old/run/detail.md',
        'after: missing reports/adopted/run/empty',
        'after: unresolved reports/adopted/run/detail.md',
    ]


def test_group_members_are_exact_paths_including_empty_directories(tmp_path):
    root = tmp_path / 'site'
    for nested in ('run1/empty', 'run2/empty', 'private/raw'):
        (root / nested).mkdir(parents=True)
    for rel in ('run1/result.txt', 'run2/result.txt', 'private/raw/hidden.txt'):
        (root / rel).write_text('measured')
    before = inventory(root, ('private',))
    after = inventory(root, ('private',))
    paths = ['run1', 'run2', 'run1/empty', 'run2/empty', 'run1/result.txt', 'run2/result.txt']
    record = {'phase': 'both', 'paths': paths, 'disposition': 'retained_with_reason',
              'basis': 'Independent runs and expected empty output directories.', 'evidence': 'Run manifests.'}
    ledger = {'groups': [record]}
    assert check(before, after, ledger) == []
    paths.remove('run2/result.txt')
    assert check(before, after, ledger) == ['before: missing run2/result.txt', 'after: missing run2/result.txt']
    paths.append('private')
    assert 'before: unlisted in snapshot private' in check(before, after, ledger)


def test_shared_dispositions_cannot_hide_changes_or_duplicates(tmp_path):
    file = tmp_path / 'report.md'
    file.write_text('draft')
    before = inventory(tmp_path)
    file.write_text('corrected evidence')
    after = inventory(tmp_path)
    record = {'disposition': 'resolved', 'basis': 'Corrected statement.', 'evidence': 'Table 2.'}
    shared = dict(record, phase='both', paths=['report.md'])
    assert check(before, after, {'groups': [shared]})
    ledger = {'before': {'report.md': record}, 'groups': [dict(shared, phase='after')]}
    assert check(before, after, ledger) == []
    ledger['groups'].append(dict(shared, phase='before'))
    assert check(before, after, ledger)


def test_vanished_or_replaced_file_cannot_be_marked_retained(tmp_path):
    (tmp_path / 'result.txt').write_text('evidence')
    before = inventory(tmp_path)
    record = {'disposition': 'retained_with_reason', 'basis': 'Retain the original.', 'evidence': 'Result log.'}
    (tmp_path / 'result.txt').unlink()
    assert check(before, inventory(tmp_path), {'before': {'result.txt': record}, 'after': {}})
    (tmp_path / 'result.txt').mkdir()
    assert check(before, inventory(tmp_path), {'before': {'result.txt': record}, 'after': {'result.txt': record}})


@pytest.mark.parametrize('grouped', [False, True], ids=['legacy-rows', 'single-phase-groups'])
def test_same_name_file_replacement_requires_disposition_for_original(tmp_path, grouped):
    report = tmp_path / 'report.md'
    report.write_text('Protocol A failed.')
    before = inventory(tmp_path)
    replacement = tmp_path / 'replacement.md'
    replacement.write_text('Protocol A failed. Protocol B succeeded.')
    replacement.replace(report)
    after = inventory(tmp_path)

    original = {'disposition': 'retained_with_reason', 'basis': 'Original draft kept in place.',
                'evidence': 'The path report.md still exists.'}
    current = {'disposition': 'retained_with_reason', 'basis': 'Current report.',
               'evidence': 'Verified both protocols in report.md.'}
    if grouped:
        original.update(phase='before', paths=['report.md'])
        current.update(phase='after', paths=['report.md'])
        ledger = {'groups': [original, current]}
    else:
        ledger = {'before': {'report.md': original}, 'after': {'report.md': current}}
    assert check(before, after, ledger) == ['before: retained file metadata changed: report.md']

    original.update(disposition='resolved', basis='Original draft superseded.',
                    evidence='Verified the original Protocol A failure in the replacement report.')
    assert check(before, after, ledger) == []


def test_incomplete_or_incompatible_snapshot_fails_closed(tmp_path):
    (tmp_path / 'nested').mkdir()
    snapshot = inventory(tmp_path)
    cut = dict(snapshot, directories=[])
    assert check(cut, cut, {'before': {}, 'after': {}})
    assert check(snapshot, dict(snapshot, opaque=['private']), {'before': {}, 'after': {}})
    legacy = dict(snapshot)
    del legacy['directories']
    assert check(legacy, legacy, {'before': {}, 'after': {}})
    future = dict(snapshot, schema=2)
    assert check(future, future, {'before': {}, 'after': {}})
    (tmp_path / 'data').touch()
    stripped = inventory(tmp_path)
    stripped['entries']['data'] = None
    row = {'phase': 'both', 'paths': ['nested', 'data'], 'disposition': 'retained_with_reason',
           'basis': 'Retained', 'evidence': 'Log'}
    assert check(stripped, stripped, {'groups': [row]})
