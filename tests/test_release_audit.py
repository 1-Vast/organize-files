from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_audit  # noqa: E402
import tidy_audit  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def valid_report() -> dict:
    return {
        "schema": 1,
        "scope": {
            "root": str(ROOT),
            "exclusions": [{"path": "data", "status": "opaque-inventoried", "reason": "raw inputs"}],
        },
        "inventory": {
            "before": {"files": 2, "dirs": 1, "bytes": 20, "root_entries": 2},
            "after": {"files": 1, "dirs": 1, "bytes": 10, "root_entries": 1},
        },
        "findings": [{
            "id": "finding:1",
            "path": "src/example.md",
            "disposition": "resolved",
            "evidence": ["move-plan.json"],
        }],
        "operations": [{"op": "move", "source": "a", "target": "b", "outcome": "verified"}],
        "links": {"checked": 1, "broken": []},
        "tests": [{"command": "pytest", "returncode": 0}],
        "git": {"branch": "main", "commit": "abc", "remote_commit": "abc", "clean": True},
        "review": {"independent_reviewer": "reviewer", "verdict": "PASS"},
        "recovery": {"manifest": "CHANGELOG.md", "verified": True},
        "coverage": {
            "findings": {"manifest": "CHANGELOG.md", "verified": True, "dispositioned": 1},
            "archive": {"manifest": "CHANGELOG.md", "verified": True, "paths_verified": 0},
            "delete": {
                "manifest": "CHANGELOG.md",
                "verified": True,
                "paths_verified": 0,
                "bytes_removed_verified": 0,
            },
        },
        "tidy_audit": {"root": str(ROOT), "findings": [{"id": "finding:1", "path": "src/example.md"}]},
        "status": "COMPLETE",
    }


def test_valid_report_passes() -> None:
    assert release_audit.validate(valid_report()) == []


def test_existing_report_with_numeric_ids_still_passes() -> None:
    report = valid_report()
    report["findings"][0]["id"] = report["tidy_audit"]["findings"][0]["id"] = 1
    assert release_audit.validate(report) == []


def test_scan_can_be_used_directly_as_disposition_evidence(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").touch()
    (tmp_path / "notes 2024.3.5 to 2025.4.6.md").touch()
    report = valid_report()
    report["scope"]["root"] = str(tmp_path)
    report["tidy_audit"] = tidy_audit.audit(tmp_path)
    items = report["tidy_audit"]["findings"]
    assert len([item for item in items if item["kind"] == "date format"]) == 2
    report["findings"] = [
        {"id": item["id"], "path": item["path"], "disposition": "retained_with_reason",
         "evidence": "The referenced legacy report keeps its original filename."}
        for item in items
    ]
    report["coverage"]["findings"]["dispositioned"] = len(items)
    assert release_audit.validate(report) == []


def test_empty_scan_duplicate_scan_id_and_wrong_coverage_are_rejected() -> None:
    report = valid_report()
    report["tidy_audit"]["findings"].clear()
    assert release_audit.validate(report)
    report["findings"].clear()
    report["coverage"]["findings"]["dispositioned"] = 0
    assert release_audit.validate(report) == []

    report = valid_report()
    report["tidy_audit"]["findings"] *= 2
    assert release_audit.validate(report)
    report = valid_report()
    report["coverage"]["findings"]["dispositioned"] = 0
    assert release_audit.validate(report)


def test_complete_report_rejects_missing_finding_and_remote_match() -> None:
    report = valid_report()
    report["findings"][0].pop("evidence")
    report["git"]["remote_commit"] = "different"
    assert release_audit.validate(report)


def test_complete_report_rejects_incomplete_dispositions() -> None:
    for disposition in ("deferred", "blocked", "excluded", "unknown"):
        report = valid_report()
        report["findings"][0]["disposition"] = disposition
        assert release_audit.validate(report)


def test_empty_tests_inventory_and_operations_fail() -> None:
    report = valid_report()
    report["tests"] = []
    report["operations"] = []
    report["inventory"]["before"].pop("bytes")
    assert len(release_audit.validate(report)) >= 3


def test_excluded_finding_requires_scope_coverage() -> None:
    report = valid_report()
    report["status"] = "PARTIAL"
    report["findings"][0]["disposition"] = "excluded"
    report["findings"][0]["path"] = "src/example.md"
    assert release_audit.validate(report)
    report["findings"][0]["path"] = "data/example.md"
    report["tidy_audit"]["findings"][0]["path"] = "data/example.md"
    assert release_audit.validate(report) == []


def test_check_git_uses_actual_repository_state(tmp_path: Path) -> None:
    report = valid_report()
    report["git"]["repository"] = str(tmp_path)

    class Result:
        def __init__(self, stdout: str, returncode: int = 0) -> None:
            self.stdout = stdout
            self.returncode = returncode

    def fake_run(command: list[str], **_: object) -> Result:
        operation = command[3:]
        outputs = {
            ("status", "--porcelain"): " M file.txt",
            ("branch", "--show-current"): "main",
            ("rev-parse", "HEAD"): "abc",
            ("ls-remote", "--exit-code", "--refs", "origin", "refs/heads/main"): "abc\trefs/heads/main",
        }
        return Result(outputs.get(tuple(operation), ""))

    with patch.object(release_audit.subprocess, "run", side_effect=fake_run):
        errors = release_audit.validate(report, check_git=True)
    assert errors == ["working tree is not clean"]


def test_malformed_git_and_mismatched_tidy_path_fail() -> None:
    report = valid_report()
    report["git"] = None
    assert release_audit.validate(report)
    report = valid_report()
    report["tidy_audit"]["findings"][0]["path"] = "other.md"
    assert release_audit.validate(report)


def test_check_git_reads_published_branch_even_when_tracking_ref_is_stale(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-b", "main", str(origin)], check=True)
    commit = [
        "git", "-C", str(origin), "-c", "user.name=Test", "-c", "user.email=test@example.com",
        "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m",
    ]
    subprocess.run([*commit, "initial"], check=True)
    subprocess.run(["git", "clone", str(origin), str(checkout)], check=True)
    accepted = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    report = valid_report()
    report["git"].update(repository=str(checkout), commit=accepted, remote_commit=accepted)
    assert release_audit.validate(report, check_git=True) == []

    subprocess.run([*commit, "later publication"], check=True)
    assert release_audit.validate(report, check_git=True) == ["reported remote commit does not match origin"]


def test_boolean_counts_are_rejected() -> None:
    report = valid_report()
    report["inventory"]["before"]["files"] = True
    report["coverage"]["delete"]["paths_verified"] = True
    assert len(release_audit.validate(report)) >= 2
