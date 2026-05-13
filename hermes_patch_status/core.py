"""Core logic: parse local patches, query upstream PRs, build status records."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

# Match the FIRST `#NNN` token in a commit message. Conventional commits put
# the PR reference at the end of the subject line (e.g. "fix(x): summary (#123)")
# but body text may also reference unrelated PRs. We pick the subject-line one
# when present, falling back to the first body match.
_PR_RE = re.compile(r"#(\d{1,7})\b")


@dataclass(frozen=True)
class LocalPatch:
    sha: str
    short_sha: str
    subject: str
    pr_number: Optional[int]

    @property
    def has_pr(self) -> bool:
        return self.pr_number is not None


@dataclass(frozen=True)
class PRStatus:
    number: int
    state: str  # "OPEN", "MERGED", "CLOSED", or "UNKNOWN"
    title: str = ""
    url: str = ""
    error: Optional[str] = None

    @property
    def is_terminal(self) -> bool:
        """True when the PR has either merged or been closed (i.e. local patch is safe to drop)."""
        return self.state in {"MERGED", "CLOSED"}


@dataclass
class PatchRecord:
    """Composite of local patch + remote PR status."""
    patch: LocalPatch
    pr: Optional[PRStatus] = None

    @property
    def display_state(self) -> str:
        if not self.patch.has_pr:
            return "NO_PR"
        if self.pr is None:
            return "PR_LOOKUP_FAILED"
        return self.pr.state

    @property
    def can_drop_locally(self) -> bool:
        """Local patch can be dropped (upstream squash-merge will dedupe on next pull)."""
        return self.pr is not None and self.pr.is_terminal

    def to_dict(self) -> dict:
        out = {
            "sha": self.patch.sha,
            "short_sha": self.patch.short_sha,
            "subject": self.patch.subject,
            "pr_number": self.patch.pr_number,
            "display_state": self.display_state,
            "can_drop_locally": self.can_drop_locally,
        }
        if self.pr is not None:
            out["pr"] = asdict(self.pr)
        return out


class GitError(RuntimeError):
    """Raised when a git command fails."""


class GHError(RuntimeError):
    """Raised when a gh command fails."""


# ─── Git ────────────────────────────────────────────────────────────────────

def _run_git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise GitError(
            f"git {' '.join(args)} failed (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout


def extract_pr_number(commit_subject_and_body: str) -> Optional[int]:
    """Parse a commit message and return the PR number, if any.

    Strategy:
      1. Prefer the LAST `#NNN` on the subject line (matches conventional
         commits like `fix(x): summary (#123)`).
      2. Else, scan the body for an explicit `(#NNN)` parenthesized form
         (high-signal: that's how git/gh formats merge-commit refs).
      3. Else, take the LAST `#NNN` in the body (companion-PR refs like
         "Companion to #X" typically appear early; the commit's own PR
         reference, when present, tends to land near the end).
    """
    lines = commit_subject_and_body.splitlines()
    subject = lines[0] if lines else ""
    body = "\n".join(lines[1:])

    subject_matches = _PR_RE.findall(subject)
    if subject_matches:
        return int(subject_matches[-1])

    # Prefer parenthesized `(#NNN)` in body — high-confidence signal.
    paren_matches = re.findall(r"\(#(\d{1,7})\)", body)
    if paren_matches:
        return int(paren_matches[0])

    body_matches = _PR_RE.findall(body)
    if body_matches:
        return int(body_matches[-1])
    return None


def discover_local_patches(repo: Path, upstream_ref: str = "origin/main") -> list[LocalPatch]:
    """List commits on the current branch that are NOT on `upstream_ref`.

    Uses %x00 as the field separator (safe — never appears in commit data).
    Each record: full SHA <NUL> short SHA <NUL> full message <NUL>.
    """
    out = _run_git(
        [
            "log",
            "--reverse",
            "--format=%H%x00%h%x00%B%x1e",  # %x1e = record separator
            f"{upstream_ref}..HEAD",
        ],
        cwd=repo,
    )
    patches: list[LocalPatch] = []
    # Strip trailing whitespace and split on record separator.
    for raw in out.strip().split("\x1e"):
        raw = raw.strip()
        if not raw:
            continue
        parts = raw.split("\x00")
        if len(parts) < 3:
            continue
        sha, short_sha, message = parts[0], parts[1], parts[2]
        subject = message.splitlines()[0] if message else ""
        patches.append(
            LocalPatch(
                sha=sha,
                short_sha=short_sha,
                subject=subject,
                pr_number=extract_pr_number(message),
            )
        )
    return patches


# ─── GitHub via gh CLI ───────────────────────────────────────────────────────

def _gh_available() -> bool:
    return shutil.which("gh") is not None


def fetch_pr_status(repo_slug: str, pr_number: int) -> PRStatus:
    """Query `gh pr view` for a PR's state, title, url.

    `repo_slug` is the GitHub `owner/name` form (e.g. `NousResearch/hermes-agent`).
    On any failure (network, gh missing, PR not found) returns a PRStatus
    with state=UNKNOWN and an `error` field — never raises.
    """
    if not _gh_available():
        return PRStatus(
            number=pr_number, state="UNKNOWN", error="gh CLI not installed"
        )
    proc = subprocess.run(
        [
            "gh", "pr", "view", str(pr_number),
            "--repo", repo_slug,
            "--json", "state,title,url",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if proc.returncode != 0:
        return PRStatus(
            number=pr_number,
            state="UNKNOWN",
            error=(proc.stderr.strip() or proc.stdout.strip() or "gh failed")[:200],
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return PRStatus(
            number=pr_number,
            state="UNKNOWN",
            error=f"json decode: {exc}",
        )
    return PRStatus(
        number=pr_number,
        state=str(data.get("state", "UNKNOWN")).upper(),
        title=data.get("title", ""),
        url=data.get("url", ""),
    )


def search_pr_by_subject(repo_slug: str, subject: str, author: Optional[str] = None) -> Optional[PRStatus]:
    """Best-effort PR lookup by commit subject text.

    Used as a fallback when a commit message contains no `#NNN` reference.
    Searches for OPEN PRs by exact title match first, then any state. Returns
    the most-recent match, or None if nothing plausible turns up.

    `author` is optional — pass the GitHub login to narrow the search (e.g.
    `Kyzcreig`). Without it, the search is repo-wide.
    """
    if not _gh_available():
        return None
    # `gh pr list --search` accepts GitHub search syntax. Quote the subject
    # to make it a phrase search. Strip parenthetical PR refs from the
    # subject before searching — they confuse the search.
    cleaned = re.sub(r"\s*\(#\d+\)\s*$", "", subject).strip()
    if not cleaned:
        return None
    search_terms = [f'"{cleaned}"', "in:title"]
    if author:
        search_terms.append(f"author:{author}")
    proc = subprocess.run(
        [
            "gh", "pr", "list",
            "--repo", repo_slug,
            "--state", "all",
            "--search", " ".join(search_terms),
            "--json", "number,state,title,url",
            "--limit", "3",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        results = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not results:
        return None
    # Pick the first match — gh returns most-recent first by default.
    pr = results[0]
    return PRStatus(
        number=int(pr["number"]),
        state=str(pr.get("state", "UNKNOWN")).upper(),
        title=pr.get("title", ""),
        url=pr.get("url", ""),
    )


# ─── Orchestration ──────────────────────────────────────────────────────────

def build_status_records(
    repo: Path,
    upstream_repo_slug: str,
    upstream_ref: str = "origin/main",
    fetcher=fetch_pr_status,
    subject_searcher=search_pr_by_subject,
    author: Optional[str] = None,
) -> list[PatchRecord]:
    """Discover local patches and fetch PR status for each.

    For patches WITH a `#NNN` ref in the commit message, queries by number.
    For patches WITHOUT, falls back to `subject_searcher` (subject-text search).
    Both `fetcher` and `subject_searcher` are parameterized for testability.
    Pass `subject_searcher=None` to disable the fallback (faster, less network).
    """
    patches = discover_local_patches(repo, upstream_ref=upstream_ref)
    records: list[PatchRecord] = []
    for patch in patches:
        if patch.has_pr:
            pr = fetcher(upstream_repo_slug, patch.pr_number)
        elif subject_searcher is not None:
            pr = subject_searcher(upstream_repo_slug, patch.subject, author=author)
            # If the subject-search finds a PR, upgrade the LocalPatch's
            # pr_number so display/JSON consumers see it as a normal hit.
            if pr is not None:
                patch = LocalPatch(
                    sha=patch.sha, short_sha=patch.short_sha,
                    subject=patch.subject, pr_number=pr.number,
                )
        else:
            pr = None
        records.append(PatchRecord(patch=patch, pr=pr))
    return records
