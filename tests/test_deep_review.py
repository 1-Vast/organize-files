import errno
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import deep_review


def run(script, *args, expected=0):
    process = subprocess.run([sys.executable, '-I', str(SCRIPTS / script), *map(str, args)],
                             capture_output=True, text=True, encoding='utf-8')
    assert process.returncode == expected, (process.stdout, process.stderr)
    return process.stdout


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def test_pair_of_captures_and_draft_use_legacy_verifier(tmp_path):
    root = tmp_path / 'project'
    (root / 'nested' / 'empty').mkdir(parents=True)
    (root / 'hidden').mkdir()
    (root / 'hidden' / 'only-here.txt').write_text('excluded')
    retained = root / 'nested' / 'a.txt'
    retained.write_text('shared source')
    changed = root / 'nested' / 'b.txt'
    changed.write_text('old')
    (root / 'typed').touch()
    (root / 'removed.txt').touch()
    before, after, draft = (tmp_path / name for name in ('before.json', 'after.json', 'draft.json'))
    arguments = ['--opaque', 'hidden']
    result = json.loads(run('deep_review.py', 'capture', root, before, *arguments))
    snapshot = read(before)
    assert result['files'] == 4 and 'entries' not in result
    assert result['consistency_scan_seconds'] == snapshot['consistency_scan_seconds']
    assert result['findings'] == len(snapshot['tidy_audit']['findings'])
    assert 'hidden/only-here.txt' not in before.read_text(encoding='utf-8')
    assert snapshot['tidy_audit']['counts']['files'] == 4
    changed.write_text('now changed')
    (root / 'typed').unlink()
    (root / 'typed').mkdir()
    (root / 'removed.txt').rename(root / 'added.txt')
    run('deep_review.py', 'capture', root, after, *arguments)
    run('deep_review.py', 'draft', before, after, draft)
    ledger = read(draft)
    assert all(g['disposition'] == 'pending' and g['evidence'] == '' for g in ledger['groups'])
    rows = {phase: {p for g in ledger['groups'] if g['phase'] == phase for p in g['paths']}
            for phase in ('both', 'before', 'after')}
    assert rows == {'both': {'nested', 'nested/a.txt', 'nested/empty'},
                    'before': {'nested/b.txt', 'removed.txt', 'typed'},
                    'after': {'nested/b.txt', 'added.txt', 'typed'}}
    assert all(len({p.rpartition('/')[0] for p in g['paths']}) == 1 for g in ledger['groups'])
    assert 'unresolved' in run('check_deep_coverage.py', before, after, draft, expected=1)
    for group in ledger['groups']:
        group.update(disposition='resolved', basis='Reviewed source records.', evidence='Opened the matching records.')
    draft.write_text(json.dumps(ledger), encoding='utf-8')
    assert 'verified' in run('check_deep_coverage.py', before, after, draft)
    original = before.read_bytes()
    run('deep_review.py', 'capture', root, before, expected=2)
    assert before.read_bytes() == original
    run('deep_review.py', 'capture', root, root / 'unsafe.json', expected=2)
    assert not (root / 'unsafe.json').exists()


def test_reviewed_groups_only_reused_for_exact_pair_and_scope(tmp_path):
    root = tmp_path / 'project'
    (root / 'new').mkdir(parents=True)
    (root / 'record.txt').touch()
    before, after, prior, output = (tmp_path / name for name in ('before', 'after', 'prior', 'out'))
    deep_review.capture(root, before, [])
    (root / 'record.txt').write_text('changed')
    deep_review.capture(root, after, [])
    deep_review.draft(before, after, prior, None)
    ledger = read(prior)
    reviewed = next(g for g in ledger['groups'] if g['phase'] == 'after')
    reviewed.update(disposition='resolved', basis='Checked amended record.', evidence='Read it.')
    pending = next(g for g in ledger['groups'] if g['phase'] == 'both')
    pending.update(disposition='blocked', basis='An independent decision is still pending.')
    prior.write_text(json.dumps(ledger), encoding='utf-8')
    result = deep_review.draft(before, after, output, prior)
    assert reviewed in read(output)['groups'] and pending in read(output)['groups']
    assert result['unresolved_groups'] == 2
    with pytest.raises(ValueError, match='different snapshot pair'):
        deep_review.draft(after, before, tmp_path / 'wrong-pair', prior)
    reviewed['paths'] = ['foreign']
    prior.write_text(json.dumps(ledger), encoding='utf-8')
    with pytest.raises(ValueError, match='outside'):
        deep_review.draft(before, after, tmp_path / 'wrong-scope', prior)


def test_output_published_only_on_success_and_never_clobbered(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    output = tmp_path / 'new.json'
    def fail_audit(*args, **kwargs):
        raise OSError('failed audit')
    monkeypatch.setattr(deep_review, 'audit', fail_audit)
    with pytest.raises(OSError, match='failed audit'):
        deep_review.capture(root, output, [])
    assert not output.exists()
    with pytest.raises(TypeError):
        deep_review.publish(output, {'broken': object()})
    assert not output.exists() and not list(tmp_path.glob('.deep-review-*.partial'))

    publish_call = 'rename' if os.name == 'nt' else 'link'
    original_publish = getattr(os, publish_call)
    def concurrent_write(source, target):
        Path(target).write_text('another writer')
        original_publish(source, target)
    monkeypatch.setattr(os, publish_call, concurrent_write)
    with pytest.raises(FileExistsError):
        deep_review.publish(output, {'complete': True})
    assert output.read_text() == 'another writer'
    assert not list(tmp_path.glob('.deep-review-*.partial'))


def test_final_checker_binds_exact_captures_and_accepts_legacy_rows(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    doc = root / 'report.md'
    doc.write_text('original')
    before, after, later, ledger = [tmp_path / p for p in ('before', 'after', 'later', 'ledger')]
    deep_review.capture(root, before, [])
    doc.write_text('revised')
    deep_review.capture(root, after, [])
    deep_review.draft(before, after, ledger, None)
    records = read(ledger)
    for group in records['groups']:
        group.update(disposition='resolved', basis='Reviewed revision.', evidence='Opened report.md.')
    ledger.write_text(json.dumps(records), encoding='utf-8')
    assert 'verified' in run('check_deep_coverage.py', before, after, ledger)
    doc.write_text('different document at the same path')
    deep_review.capture(root, later, [])
    assert 'hashes do not match' in run('check_deep_coverage.py', before, later, ledger, expected=1)
    assert 'hashes do not match' in run('check_deep_coverage.py', later, after, ledger, expected=1)
    del records['snapshot_sha256']
    ledger.write_text(json.dumps(records), encoding='utf-8')
    assert 'verified' in run('check_deep_coverage.py', before, after, ledger)


@pytest.mark.parametrize('mutation', ['modify', 'add', 'rename-dir'])
def test_capture_rejects_visible_drift_during_audit(tmp_path, monkeypatch, mutation):
    root = tmp_path / 'project'
    root.mkdir()
    doc = root / 'report.txt'
    doc.write_text('before')
    (root / 'empty').mkdir()
    original_audit = deep_review.audit
    def concurrent_change(*args, **kwargs):
        if mutation == 'modify':
            doc.write_text('amended content')
        elif mutation == 'add':
            (root / 'new.txt').touch()
        else:
            (root / 'empty').rename(root / 'relocated')
        return original_audit(*args, **kwargs)
    monkeypatch.setattr(deep_review, 'audit', concurrent_change)
    with pytest.raises(ValueError, match='changed during capture'):
        deep_review.capture(root, tmp_path / 'out', [])
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('error_code', sorted({errno.ENOTSUP, errno.EOPNOTSUPP}))
def test_missing_hardlink_support_explains_external_destination(tmp_path, monkeypatch, error_code):
    def unsupported(*args):
        raise OSError(error_code, 'filesystem does not support links')
    simulated_posix = SimpleNamespace(name='posix', link=unsupported, fsync=os.fsync)
    monkeypatch.setattr(deep_review, 'os', simulated_posix)
    out = tmp_path / 'out'
    with pytest.raises(OSError, match='permits hard links'):
        deep_review.publish(out, {'complete': True})
    assert not out.exists()
