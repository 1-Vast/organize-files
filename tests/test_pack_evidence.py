import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import pack_evidence


def test_cli_writes_verified_relative_members_and_empty_dirs(tmp_path):
    source = tmp_path / 'source'
    (source / 'deep' / 'empty').mkdir(parents=True)
    (source / 'also').mkdir()
    data = b'measurement\x00' * 100_000
    (source / 'deep' / 'result.dat').write_bytes(data)
    output = tmp_path / 'artifact.zip'
    process = subprocess.run([sys.executable, '-I', str(SCRIPTS / 'pack_evidence.py'),
                              str(source), str(output)], check=True, capture_output=True)
    report = json.loads(process.stdout)
    assert report == {'files': 1, 'bytes': len(data), 'empty_directories': ['also/', 'deep/empty/'],
                      'members': {'deep/result.dat': hashlib.sha256(data).hexdigest()}}
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == {'also/', 'deep/empty/', 'deep/result.dat'}
        assert archive.read('deep/result.dat') == data
    assert (source / 'deep' / 'result.dat').read_bytes() == data


def test_refuses_overwrite_and_source_containment(tmp_path):
    src = tmp_path / 'source'
    src.mkdir()
    out = tmp_path / 'result.zip'
    out.write_bytes(b'prior evidence')
    with pytest.raises(FileExistsError):
        pack_evidence.pack(src, out)
    assert out.read_bytes() == b'prior evidence'
    with pytest.raises(ValueError):
        pack_evidence.pack(src, src / 'result.zip')


@pytest.mark.parametrize(('path', 'protected'),
                         [('.env', []), ('.idea/deployment.xml', []), ('nested/records', ['nested'])])
def test_rejects_whole_package_on_protected_member(tmp_path, path, protected):
    source = tmp_path / 'source'
    file = source / path
    file.parent.mkdir(parents=True)
    file.write_text('untouched')
    out = tmp_path / 'new.zip'
    with pytest.raises(ValueError, match='Protected'):
        pack_evidence.pack(source, out, protected)
    assert not out.exists()


def test_hard_link_to_external_file_refused(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    outside = tmp_path / 'other'
    outside.write_bytes(b'untouched')
    os.link(outside, source / 'alias')
    with pytest.raises(ValueError, match='linked'):
        pack_evidence.pack(source, tmp_path / 'result.zip')
    assert not (tmp_path / 'result.zip').exists()


def test_zip_readback_failure_does_not_publish_or_change_source(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    file = source / 'result.dat'
    file.write_bytes(b'original')
    out = tmp_path / 'result.zip'
    monkeypatch.setattr(pack_evidence.hashlib, 'file_digest', lambda *args: hashlib.sha256(b'bad'))
    with pytest.raises(ValueError, match='verify'):
        pack_evidence.pack(source, out)
    assert set(tmp_path.iterdir()) == {source}
    assert file.read_bytes() == b'original'


def test_directory_aliases_at_all_boundaries_are_refused(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    source = tmp_path / 'source'
    source.mkdir()
    alias = source / 'linked'
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(outside), str(alias))
    else:
        alias.symlink_to(outside, target_is_directory=True)
    cases = [(source, tmp_path / 'result.zip'), (alias, tmp_path / 'result.zip'),
             (outside, alias / 'result.zip')]
    for root, output in cases:
        with pytest.raises(ValueError, match='[Ll]ink'):
            pack_evidence.pack(root, output)
        assert not output.exists()


def test_tree_change_after_streaming_rejects_whole_package(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'one').write_bytes(b'one')
    real_inventory = pack_evidence.inventory
    count = 0

    def change_before_final_scan(root, protected):
        nonlocal count
        if count:
            (source / 'two').write_bytes(b'two')
        count += 1
        return real_inventory(root, protected)

    monkeypatch.setattr(pack_evidence, 'inventory', change_before_final_scan)
    with pytest.raises(ValueError, match='tree changed'):
        pack_evidence.pack(source, tmp_path / 'result.zip')
    assert set(tmp_path.iterdir()) == {source}


def test_cli_checks_source_members_and_output_boundaries(tmp_path):
    ordinary = tmp_path / 'records'
    ordinary.mkdir()
    member_tree = tmp_path / 'archive-parts'
    member_tree.mkdir()
    (member_tree / 'tokens.json').write_bytes(b'fictional test data')
    private = tmp_path / 'private_key.txt'
    private.mkdir()
    child = private / 'nested'
    child.mkdir()
    cases = [(member_tree, tmp_path / 'a.zip'), (child, tmp_path / 'b.zip'),
             (private, tmp_path / 'c.zip'), (ordinary, child / 'd.zip'),
             (ordinary, tmp_path / 'tokens.zip')]
    for source, output in cases:
        result = subprocess.run([sys.executable, '-I', str(SCRIPTS / 'pack_evidence.py'),
                                 str(source), str(output)], capture_output=True)
        assert result.returncode == 2 and b'Protected' in result.stderr
        assert not output.exists()


def test_exclusive_publish_preserves_concurrently_created_target(tmp_path, monkeypatch):
    src = tmp_path / 'source'
    src.mkdir()
    (src / 'record').write_text('source')
    out = tmp_path / 'archive.zip'
    method = 'rename' if os.name == 'nt' else 'link'
    publish = getattr(os, method)

    def competing_writer(stage, output):
        output.write_bytes(b'concurrent publication')
        return publish(stage, output)

    monkeypatch.setattr(os, method, competing_writer)
    with pytest.raises(FileExistsError):
        pack_evidence.pack(src, out)
    assert out.read_bytes() == b'concurrent publication'
    assert set(tmp_path.iterdir()) == {src, out}
