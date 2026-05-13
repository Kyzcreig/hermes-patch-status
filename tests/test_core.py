"""Tests for hermes_patch_status.core."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hermes_patch_status.core import (
    GitError,
    LocalPatch,
    PRStatus,
    build_status_records,
    discover_local_patches,
    extract_pr_number,
    fetch_pr_status,
)


# ─── extract_pr_number ───────────────────────────────────────────────────────

class TestExtractPRNumber:
    def test_subject_line_pr_at_end(self):
        msg = "fix(x): summary (#123)\n\nBody text here."
        assert extract_pr_number(msg) == 123

    def test_subject_line_takes_last_when_multiple(self):
        msg = "Revert #100 because of #456"
        assert extract_pr_number(msg) == 456

    def test_body_fallback_when_subject_clean(self):
        # Strategy 3: last match in body, when no parens form is present.
        msg = "fix(x): summary\n\nFixes #999, see also #1000"
        assert extract_pr_number(msg) == 1000

    def test_body_paren_form_wins_over_bare(self):
        # Strategy 2: explicit `(#NNN)` parens beat bare `#NNN` regardless of position.
        msg = "fix(x): summary\n\nCompanion to #100. Fixes (#999)."
        assert extract_pr_number(msg) == 999

    def test_no_pr_returns_none(self):
        assert extract_pr_number("fix(x): summary\n\nbody") is None
        assert extract_pr_number("") is None

    def test_ignores_long_numbers(self):
        # 8-digit number isn't a PR reference, regex limit is 7
        assert extract_pr_number("fix: ref to #12345678") is None


# ─── discover_local_patches ───────────────────────────────────────────────────

@pytest.fixture
def fake_git_repo(tmp_path: Path) -> Path:
    """Create a tiny throwaway git repo with two commits ahead of 'upstream'."""
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, env={**env, "PATH": "/usr/bin:/bin"}, capture_output=True)
    git("init", "-b", "main", "-q")
    (repo / "f.txt").write_text("a")
    git("add", "f.txt")
    git("commit", "-m", "initial commit", "-q")
    # Tag a fake "upstream" ref at this point.
    git("branch", "upstream")
    # Add two local patches.
    (repo / "f.txt").write_text("b")
    git("commit", "-am", "fix(core): first local patch (#100)", "-q")
    (repo / "f.txt").write_text("c")
    git("commit", "-am", "fix(core): second local patch (#200)", "-q")
    return repo


class TestDiscoverLocalPatches:
    def test_basic_two_patches(self, fake_git_repo):
        patches = discover_local_patches(fake_git_repo, upstream_ref="upstream")
        assert len(patches) == 2
        # discover_local_patches uses --reverse, so oldest first.
        assert patches[0].subject == "fix(core): first local patch (#100)"
        assert patches[0].pr_number == 100
        assert patches[1].subject == "fix(core): second local patch (#200)"
        assert patches[1].pr_number == 200
        # short_sha is non-empty.
        assert len(patches[0].short_sha) >= 4

    def test_no_patches_when_on_upstream(self, fake_git_repo):
        subprocess.run(
            ["git", "reset", "--hard", "upstream"],
            cwd=fake_git_repo, check=True, capture_output=True,
        )
        patches = discover_local_patches(fake_git_repo, upstream_ref="upstream")
        assert patches == []

    def test_raises_on_missing_ref(self, fake_git_repo):
        with pytest.raises(GitError):
            discover_local_patches(fake_git_repo, upstream_ref="nonexistent-ref")


# ─── fetch_pr_status ─────────────────────────────────────────────────────────

class TestFetchPRStatus:
    def test_open_pr(self, monkeypatch):
        fake = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=json.dumps({"state": "OPEN", "title": "T", "url": "U"}),
            stderr="",
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: True)
        status = fetch_pr_status("owner/repo", 42)
        assert status.state == "OPEN"
        assert status.title == "T"
        assert status.url == "U"
        assert status.error is None
        assert not status.is_terminal

    def test_merged_pr_is_terminal(self, monkeypatch):
        fake = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=json.dumps({"state": "MERGED", "title": "T", "url": "U"}),
            stderr="",
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: True)
        status = fetch_pr_status("owner/repo", 42)
        assert status.state == "MERGED"
        assert status.is_terminal

    def test_gh_missing_returns_unknown(self, monkeypatch):
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: False)
        status = fetch_pr_status("owner/repo", 42)
        assert status.state == "UNKNOWN"
        assert "gh CLI" in status.error

    def test_gh_failure_captured_in_error(self, monkeypatch):
        fake = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="not found"
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: True)
        status = fetch_pr_status("owner/repo", 42)
        assert status.state == "UNKNOWN"
        assert "not found" in status.error


# ─── build_status_records ────────────────────────────────────────────────────

# ─── search_pr_by_subject ────────────────────────────────────────────────────

class TestSearchPRBySubject:
    def test_returns_first_match(self, monkeypatch):
        results = [
            {"number": 999, "state": "OPEN", "title": "fix: thing", "url": "u/999"},
            {"number": 998, "state": "MERGED", "title": "fix: thing", "url": "u/998"},
        ]
        fake = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps(results), stderr=""
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: True)
        from hermes_patch_status.core import search_pr_by_subject
        status = search_pr_by_subject("owner/repo", "fix: thing")
        assert status.number == 999
        assert status.state == "OPEN"

    def test_no_match_returns_none(self, monkeypatch):
        fake = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="[]", stderr=""
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: True)
        from hermes_patch_status.core import search_pr_by_subject
        assert search_pr_by_subject("owner/repo", "fix: thing") is None

    def test_strips_pr_suffix_from_subject(self, monkeypatch):
        captured = {}
        def fake_run(*args, **kwargs):
            captured["args"] = args[0]
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="[]", stderr="")
        monkeypatch.setattr(subprocess, "run", fake_run)
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: True)
        from hermes_patch_status.core import search_pr_by_subject
        search_pr_by_subject("owner/repo", "fix(x): thing (#123)")
        # Search query should NOT include the (#123) suffix
        search_arg = captured["args"][captured["args"].index("--search") + 1]
        assert "(#123)" not in search_arg
        assert "fix(x): thing" in search_arg

    def test_gh_missing_returns_none(self, monkeypatch):
        monkeypatch.setattr("hermes_patch_status.core._gh_available", lambda: False)
        from hermes_patch_status.core import search_pr_by_subject
        assert search_pr_by_subject("owner/repo", "subject") is None


# ─── build_status_records: subject-search fallback ────────────────────────────

class TestSubjectSearchFallback:
    def test_falls_back_when_no_pr_ref(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@t",
               "PATH": "/usr/bin:/bin"}
        def git(*a):
            subprocess.run(["git", *a], cwd=repo, check=True, env=env, capture_output=True)
        git("init", "-b", "main", "-q")
        (repo / "f.txt").write_text("a"); git("add", "f.txt"); git("commit", "-m", "init", "-q")
        git("branch", "upstream")
        (repo / "f.txt").write_text("b"); git("commit", "-am", "fix: orphan commit no pr ref", "-q")

        fetcher_calls = []
        searcher_calls = []
        def fake_fetcher(slug, num):
            fetcher_calls.append(num); return PRStatus(number=num, state="OPEN")
        def fake_searcher(slug, subject, author=None):
            searcher_calls.append((slug, subject, author))
            return PRStatus(number=555, state="MERGED", title="t", url="u")

        records = build_status_records(
            repo, "owner/repo", upstream_ref="upstream",
            fetcher=fake_fetcher, subject_searcher=fake_searcher,
            author="someone",
        )
        assert len(records) == 1
        # fetcher should not be called — commit has no #NNN
        assert fetcher_calls == []
        # searcher should be called with the cleaned subject
        assert len(searcher_calls) == 1
        assert searcher_calls[0][0] == "owner/repo"
        assert searcher_calls[0][2] == "someone"
        # And the patch's pr_number should be upgraded
        assert records[0].patch.pr_number == 555
        assert records[0].pr.state == "MERGED"
        assert records[0].can_drop_locally
        assert records[0].display_state == "MERGED"

    def test_searcher_none_disables_fallback(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@t",
               "PATH": "/usr/bin:/bin"}
        def git(*a):
            subprocess.run(["git", *a], cwd=repo, check=True, env=env, capture_output=True)
        git("init", "-b", "main", "-q")
        (repo / "f.txt").write_text("a"); git("add", "f.txt"); git("commit", "-m", "init", "-q")
        git("branch", "upstream")
        (repo / "f.txt").write_text("b"); git("commit", "-am", "fix: orphan no pr", "-q")

        records = build_status_records(
            repo, "owner/repo", upstream_ref="upstream",
            fetcher=lambda *a, **kw: pytest.fail("shouldn't call"),
            subject_searcher=None,
        )
        assert records[0].pr is None
        assert records[0].display_state == "NO_PR"


class TestBuildStatusRecords:
    def test_full_pipeline_with_fake_fetcher(self, fake_git_repo):
        calls = []
        def fake_fetcher(slug, num):
            calls.append((slug, num))
            return PRStatus(number=num, state="MERGED" if num == 100 else "OPEN",
                            title=f"T{num}", url=f"https://x/{num}")
        records = build_status_records(
            fake_git_repo, "owner/repo",
            upstream_ref="upstream", fetcher=fake_fetcher,
            subject_searcher=None,
        )
        assert len(records) == 2
        # First patch: PR #100, MERGED → can_drop_locally
        assert records[0].patch.pr_number == 100
        assert records[0].can_drop_locally
        assert records[0].display_state == "MERGED"
        # Second patch: PR #200, OPEN → cannot drop
        assert records[1].patch.pr_number == 200
        assert not records[1].can_drop_locally
        assert records[1].display_state == "OPEN"
        # to_dict serializes cleanly
        d = records[0].to_dict()
        assert d["display_state"] == "MERGED"
        assert d["can_drop_locally"] is True
        assert d["pr"]["state"] == "MERGED"

    def test_patch_without_pr_skips_fetcher(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@t",
               "PATH": "/usr/bin:/bin"}
        def git(*a):
            subprocess.run(["git", *a], cwd=repo, check=True, env=env, capture_output=True)
        git("init", "-b", "main", "-q")
        (repo / "f.txt").write_text("a"); git("add", "f.txt"); git("commit", "-m", "init", "-q")
        git("branch", "upstream")
        (repo / "f.txt").write_text("b"); git("commit", "-am", "fix: no pr reference", "-q")

        called = []
        def fake_fetcher(slug, num):
            called.append(num)
            return PRStatus(number=num, state="OPEN")
        records = build_status_records(repo, "x/y", upstream_ref="upstream",
                                       fetcher=fake_fetcher, subject_searcher=None)
        assert len(records) == 1
        assert records[0].patch.pr_number is None
        assert records[0].pr is None
        assert records[0].display_state == "NO_PR"
        assert not records[0].can_drop_locally
        # fetcher must NOT be called for patches with no PR ref
        assert called == []
