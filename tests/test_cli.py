"""Tests for the CLI layer."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hermes_patch_status.cli import main
from hermes_patch_status.core import LocalPatch, PRStatus, PatchRecord


def _fake_records():
    return [
        PatchRecord(
            patch=LocalPatch(sha="a" * 40, short_sha="abcdef1",
                             subject="fix(x): merged change (#100)", pr_number=100),
            pr=PRStatus(number=100, state="MERGED", title="T", url="https://example/100"),
        ),
        PatchRecord(
            patch=LocalPatch(sha="b" * 40, short_sha="bbbbbb2",
                             subject="fix(y): still open (#200)", pr_number=200),
            pr=PRStatus(number=200, state="OPEN", title="T", url="https://example/200"),
        ),
    ]


def test_cli_json_mode(monkeypatch, capsys, tmp_path):
    repo = tmp_path / "fake-repo"
    repo.mkdir()
    monkeypatch.setattr(
        "hermes_patch_status.cli.build_status_records",
        lambda *a, **kw: _fake_records(),
    )
    rc = main(["--repo", str(repo), "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert len(data) == 2
    assert data[0]["display_state"] == "MERGED"
    assert data[0]["can_drop_locally"] is True
    assert data[1]["display_state"] == "OPEN"
    assert data[1]["can_drop_locally"] is False


def test_cli_table_mode(monkeypatch, capsys, tmp_path):
    repo = tmp_path / "fake-repo"
    repo.mkdir()
    monkeypatch.setattr(
        "hermes_patch_status.cli.build_status_records",
        lambda *a, **kw: _fake_records(),
    )
    rc = main(["--repo", str(repo)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "abcdef1" in out
    assert "#100" in out
    assert "MERGED" in out
    assert "2 local patches" in out
    assert "1 safe to drop" in out


def test_cli_missing_repo(monkeypatch, capsys):
    rc = main(["--repo", "/nonexistent/path/here/xyz"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "repo not found" in err


def test_cli_empty_patches(monkeypatch, capsys, tmp_path):
    repo = tmp_path / "fake-repo"
    repo.mkdir()
    monkeypatch.setattr(
        "hermes_patch_status.cli.build_status_records",
        lambda *a, **kw: [],
    )
    rc = main(["--repo", str(repo)])
    assert rc == 0
    assert "No local patches" in capsys.readouterr().out
