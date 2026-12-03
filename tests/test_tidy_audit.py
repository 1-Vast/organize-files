from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import tidy_audit  # noqa: E402


def kinds(result: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in result['findings']:
        out.setdefault(item['kind'], []).append(item['path'])
    return out


def write(path: Path, text: str = 'x') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def test_large_equal_size_files_use_full_hashes_only_for_matching_samples(tmp_path: Path, monkeypatch) -> None:
    data = b'a' * (1 << 20)
    contents = {
        'a.bin': data,
        'b.bin': data,
        'c.bin': data[:8192] + b'c' + data[8193:],
        'd.bin': data[:-1] + b'd',
        'e.bin': b'e' + data[1:],
    }
    for name, payload in contents.items():
        (tmp_path / name).write_bytes(payload)
    full_hash = tidy_audit.sha256
    hashed = []

    def record(path):
        hashed.append(path.name)
        return full_hash(path)

    monkeypatch.setattr(tidy_audit, 'sha256', record)
    duplicates = [item for item in tidy_audit.audit(tmp_path)['findings'] if item['kind'] == 'duplicate']
    assert sorted(hashed) == ['a.bin', 'b.bin', 'c.bin']
    assert len(duplicates) == 1
    assert duplicates[0]['path'] == 'a.bin'
    assert duplicates[0]['hint'].endswith(' to b.bin')


def test_unreadable_duplicate_candidates_do_not_hide_other_findings(tmp_path: Path, monkeypatch) -> None:
    for name in ('a.bin', 'b.bin', 'removed.bin', 'short.bin', 'denied.bin'):
        (tmp_path / name).write_bytes(b'x' * (1 << 20))
    original_open = Path.open
    original_hash = tidy_audit.sha256

    def changed_at_sampling(path, *args, **kwargs):
        if path.name == 'removed.bin':
            path.unlink()
        elif path.name == 'short.bin':
            with original_open(path, 'wb') as handle:
                handle.write(b'x')
        return original_open(path, *args, **kwargs)

    def denied_at_full_hash(path):
        if path.name == 'denied.bin':
            raise PermissionError('access denied')
        return original_hash(path)

    monkeypatch.setattr(Path, 'open', changed_at_sampling)
    monkeypatch.setattr(tidy_audit, 'sha256', denied_at_full_hash)
    result = tidy_audit.audit(tmp_path)
    assert kinds(result)['unreadable'] == ['denied.bin', 'removed.bin', 'short.bin']
    duplicates = [item for item in result['findings'] if item['kind'] == 'duplicate']
    assert len(duplicates) == 1 and duplicates[0]['path'] == 'a.bin'
    assert duplicates[0]['hint'].endswith(' to b.bin')


def test_flags_messy_tree_and_leaves_it_unchanged(tmp_path: Path) -> None:
    write(tmp_path / 'README.md')
    write(tmp_path / 'report final.docx', 'a')
    write(tmp_path / 'report (1).docx', 'a')
    write(tmp_path / 'demo3.py', 'print(1)')
    write(tmp_path / 'Photo.JPG', 'p')
    write(tmp_path / 'notes 2024.3.5.md', 'n')
    write(tmp_path / 'Thumbs.db', 'j')
    write(tmp_path / 'pkg' / '__pycache__' / 'm.cpython-312.pyc', 'c')
    write(tmp_path / 'stages' / '1_load.py', '1')
    write(tmp_path / 'stages' / '10_plot.py', '10')
    write(tmp_path / 'wrap' / 'inner' / 'deep.txt', 'd')
    write(tmp_path / 'docx' / 'a.docx', 'z')
    write(tmp_path / 'mixed' / 'raw_counts.csv', 'counts')
    write(tmp_path / 'mixed' / 'raw-meta.csv', 'meta')
    (tmp_path / 'empty').mkdir()
    write(tmp_path / '.git' / 'HEAD', 'ref')
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob('*'))

    result = tidy_audit.audit(tmp_path, max_root_files=3)
    found = kinds(result)

    assert 'report (1).docx' in found['copy marker']
    assert 'report final.docx' in found['version marker']
    assert found['duplicate'] == ['report (1).docx']
    assert 'demo3.py' in found['vague name']
    assert found['extension case'] == ['Photo.JPG']
    assert found['date format'] == ['notes 2024.3.5.md']
    assert found['junk'] == ['Thumbs.db']
    assert found['cache'] == ['pkg/__pycache__']
    assert found['unpadded numbering'] == ['stages']
    assert found['single-child chain'] == ['wrap']
    assert found['format-named dir'] == ['docx']
    assert found['mixed naming'] == ['mixed']
    assert found['off-style name'] == ['mixed/raw-meta.csv', 'notes 2024.3.5.md']
    assert found['empty dir'] == ['empty']
    assert found['root clutter'] == ['.']
    assert result['opaque'] == ['.git']
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob('*')) == before


def test_clean_tree_and_numbered_series_have_no_findings(tmp_path: Path) -> None:
    write(tmp_path / 'README.md')
    write(tmp_path / 'main.py', 'run')
    for page in range(1, 21):
        write(tmp_path / 'figures' / 'paper_pages' / f'page_{page:02d}.png', str(page))
    write(tmp_path / 'figures' / 'overview.png', 'o')
    write(tmp_path / 'data' / 'raw' / 'counts.csv', 'c')
    write(tmp_path / 'data' / 'processed' / 'panel.csv', 'p')
    write(tmp_path / 'data' / 'processed' / 'medal_panel.csv', 'm')
    write(tmp_path / 'src' / 'load_data.py', 'l')

    result = tidy_audit.audit(tmp_path)

    assert result['findings'] == []
    assert result['counts']['files'] == 27


def test_tree_rendering_respects_protection_boundaries(tmp_path: Path, monkeypatch) -> None:
    write(tmp_path / 'src' / 'app.py')
    for directory in ('.venv', 'GPU_VENV', 'sealed', 'frozen', '__pycache__'):
        write(tmp_path / directory / 'nested' / 'hidden.txt')
    write(tmp_path / '.npmrc')
    write(tmp_path / 'keypair.pem')
    scandir = tidy_audit.os.scandir

    def visible_scan(path):
        assert Path(path) in {tmp_path, tmp_path / 'src'}
        return scandir(path)

    monkeypatch.setattr(tidy_audit.os, 'scandir', visible_scan)
    lines = tidy_audit.tree(tmp_path, exclude=('frozen',))
    result = tidy_audit.audit(tmp_path, exclude=('frozen',))
    assert lines[0] == tmp_path.name + '/'
    assert any('.venv/  [not expanded]' in line for line in lines)
    assert any(line.endswith('app.py') for line in lines)
    assert not any(name in '\n'.join(lines) for name in ('hidden.txt', 'sealed', 'frozen', '.npmrc', 'keypair.pem'))
    assert result['counts']['files'] == 1
    assert result['opaque'] == ['.venv', 'GPU_VENV']


def test_large_duplicate_candidates_still_require_full_hashes(tmp_path: Path, monkeypatch) -> None:
    original = b'a' * (1 << 20)
    for name, data in {'a.bin': original, 'b.bin': original, 'c.bin': original[:-1] + b'b',
                       'd.bin': b'c' + original[1:]}.items():
        (tmp_path / name).write_bytes(data)
    sha256 = tidy_audit.sha256
    hashed = []

    def record_hash(path):
        hashed.append(path.name)
        return sha256(path)

    monkeypatch.setattr(tidy_audit, 'sha256', record_hash)
    result = tidy_audit.audit(tmp_path)
    duplicates = [item for item in result['findings'] if item['kind'] == 'duplicate']
    assert hashed == ['a.bin', 'b.bin']
    assert [item['path'] for item in duplicates] == ['a.bin']
    assert duplicates[0]['hint'].endswith(' to b.bin')


def test_tree_cli_reuses_audit_walk_and_honors_exclusions(tmp_path: Path, monkeypatch, capsys) -> None:
    write(tmp_path / 'data' / 'nested' / 'source.csv')
    for name in ('.git', '.idea', 'sealed', 'excluded'):
        write(tmp_path / name / 'deeper' / 'do-not-visit')
    visited = []
    scandir = tidy_audit.os.scandir

    def record(directory):
        visited.append(Path(directory))
        return scandir(directory)

    monkeypatch.setattr(tidy_audit.os, 'scandir', record)
    assert tidy_audit.main([str(tmp_path), '--tree', '--exclude', 'excluded']) == 0
    output = capsys.readouterr().out
    assert 'source.csv' in output and '[not expanded]' in output
    assert all(name not in output for name in ('sealed', 'excluded', 'do-not-visit'))
    assert visited == [tmp_path, tmp_path / 'data', tmp_path / 'data' / 'nested']


def test_tree_limit_only_limits_display_and_matches_standalone(tmp_path: Path) -> None:
    for name in ('a', 'b', 'c'):
        write(tmp_path / name / 'inner' / 'result.csv', name)
    result = tidy_audit.audit(tmp_path, tree_limit=1)
    assert result['counts']['files'] == 3
    assert result['tree'] == tidy_audit.tree(tmp_path, max_entries=1)
    assert result['tree'][-1].endswith('... 2 more')


def test_exclusion_obeys_platform_case_and_split_name_accepts_path(tmp_path: Path) -> None:
    write(tmp_path / 'Store' / 'keep.CSV')
    filename = tmp_path / 'Store' / 'keep.CSV'
    assert tidy_audit.split_name(filename) == ('keep', '.CSV')
    assert tidy_audit.split_name(filename.parent) == ('Store', '')
    result = tidy_audit.audit(tmp_path, exclude=('store',), tree_limit=25)
    expected = int(tidy_audit.os.path.normcase('Store') != tidy_audit.os.path.normcase('store'))
    assert result['counts']['files'] == expected
    assert ('keep.CSV' in '\n'.join(result['tree'])) == bool(expected)


def test_isolated_python_cli_still_loads_the_scanner(tmp_path: Path) -> None:
    import json
    import subprocess
    write(tmp_path / 'README.md', 'ok')
    completed = subprocess.run([sys.executable, '-I', tidy_audit.__file__, str(tmp_path), '--json'],
                               cwd=tmp_path, capture_output=True, check=True)
    assert json.loads(completed.stdout)['counts']['files'] == 1


def test_summary_only_preserves_counts_and_opaque(tmp_path: Path, capsys) -> None:
    import json
    write(tmp_path / "duplicate (1).txt", "x")
    write(tmp_path / "duplicate.txt", "x")
    write(tmp_path / ".git" / "HEAD", "ref")
    assert tidy_audit.main([str(tmp_path), "--summary-only"]) == 0
    compact = capsys.readouterr().out
    assert "duplicate:" in compact and "- [duplicate]" not in compact
    assert "opaque (not descended): .git" in compact
    assert tidy_audit.main([str(tmp_path), "--json", "--summary-only"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["finding_count"] > 0 and "findings" not in summary
    assert summary["opaque"] == [".git"]
    assert tidy_audit.main([str(tmp_path), "--json"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert summary["finding_count"] == len(full["findings"])
    assert summary["counts"] == full["counts"]
    assert summary["summary"] == full["summary"]
