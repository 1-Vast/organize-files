from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_reader_links.py"


def check(cwd, *args):
    return subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT), *args], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8")


def test_paths_relative_to_entry_and_arguments_relative_to_cwd(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (tmp_path / "source (1).md").touch()
    (docs / "原始 记录.tsv").touch()
    (docs / "index.md").write_text(
        '[记录](<原始 记录.tsv#结果>) and [来源](../source%20(1).md#table "Details")\n'
        '[Unrelated missing file](missing.txt)', encoding="utf-8")
    result = check(tmp_path, "docs/index.md", "source (1).md", "docs/原始 记录.tsv")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("markup", [
    "- Parent\n    - [notes](notes.md)",
    "[Notes [2024]](notes.md)",
    "[![thumbnail](figure.png)](notes.md)",
])
def test_rendered_links_are_recognized(tmp_path, markup):
    (tmp_path / "notes.md").touch()
    (tmp_path / "index.md").write_text(markup, encoding="utf-8")
    assert check(tmp_path, "index.md", "notes.md").returncode == 0


@pytest.mark.parametrize("markup", [
    "Read `notes.md` and `[notes](notes.md)`.",
    "Example ``code ` here\n[notes](notes.md)``.",
    "```markdown\n[notes](notes.md)\n```",
    "~~~~\n~~~\n[notes](notes.md)\n~~~~",
    "    [notes](notes.md)",
    r"\[notes](notes.md)",
    "![illustration](notes.md)",
    "![Read [notes](notes.md)](figure.png)",
    "[notes]<!--comment-->(notes.md)",
    "<!--\n[notes](notes.md)\n-->",
    "<pre>\n[notes](notes.md)\n</pre>",
    "[notes](https://example.com/notes.md)",
])
def test_examples_and_other_nonlinks_do_not_pass(tmp_path, markup):
    (tmp_path / "notes.md").touch()
    (tmp_path / "index.md").write_text(markup, encoding="utf-8")
    result = check(tmp_path, "index.md", "notes.md")
    assert result.returncode != 0
    assert "not linked" in result.stderr and "notes.md" in result.stderr


def test_reports_all_failed_targets_and_missing_entry(tmp_path):
    (tmp_path / "index.md").write_text("[Missing](gone.md)", encoding="utf-8")
    (tmp_path / "unlinked.md").touch()
    result = check(tmp_path, "index.md", "gone.md", "unlinked.md")
    assert result.returncode != 0
    assert "missing file: gone.md" in result.stderr
    assert "not linked: unlinked.md" in result.stderr
    result = check(tmp_path, "absent.md", "unlinked.md")
    assert result.returncode != 0
    assert "absent.md" in result.stderr


def test_missing_parser_reports_install_and_manual_check(tmp_path):
    (tmp_path / "index.md").write_text("[Notes](notes.md)", encoding="utf-8")
    (tmp_path / "notes.md").touch()
    result = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "index.md", "notes.md"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode != 0
    assert "pip install markdown-it-py" in result.stderr
    assert "rendered Markdown" in result.stderr
