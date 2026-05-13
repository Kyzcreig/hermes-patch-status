"""Command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import build_status_records

# Default to the Hermes editable install on this machine. Override with --repo.
_DEFAULT_REPO = Path.home() / ".hermes" / "hermes-agent"
_DEFAULT_UPSTREAM_SLUG = "NousResearch/hermes-agent"
_DEFAULT_UPSTREAM_REF = "origin/main"


def _format_state(state: str) -> str:
    """ANSI-color a PR state for human display. Plain string if not a TTY."""
    if not sys.stdout.isatty():
        return state
    palette = {
        "OPEN":    "\033[33m",  # yellow
        "MERGED":  "\033[32m",  # green
        "CLOSED":  "\033[31m",  # red
        "UNKNOWN": "\033[90m",  # grey
        "NO_PR":   "\033[90m",
        "PR_LOOKUP_FAILED": "\033[31m",
    }
    color = palette.get(state, "")
    reset = "\033[0m" if color else ""
    return f"{color}{state:<8}{reset}"


def _render_table(records: list, show_url: bool = False) -> str:
    if not records:
        return "No local patches ahead of upstream. ✓\n"

    rows = []
    for rec in records:
        pr_col = f"#{rec.patch.pr_number}" if rec.patch.has_pr else "—"
        state_col = _format_state(rec.display_state)
        drop_col = "yes" if rec.can_drop_locally else "no"
        subject = rec.patch.subject
        if len(subject) > 70:
            subject = subject[:67] + "..."
        rows.append((rec.patch.short_sha, pr_col, state_col, drop_col, subject))

    # Column widths from rendered cells.
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    widths[2] = max(widths[2], 8)  # state padding

    header = (
        f"{'SHA':<{widths[0]}}  "
        f"{'PR':<{widths[1]}}  "
        f"{'STATE':<{widths[2]}}  "
        f"{'DROP?':<{widths[3]}}  "
        f"{'SUBJECT'}"
    )
    out = [header, "-" * len(header)]
    for r in rows:
        out.append(
            f"{r[0]:<{widths[0]}}  "
            f"{r[1]:<{widths[1]}}  "
            f"{r[2]:<{widths[2]}}  "
            f"{r[3]:<{widths[3]}}  "
            f"{r[4]}"
        )

    if show_url:
        out.append("")
        for rec in records:
            if rec.pr and rec.pr.url:
                out.append(f"  #{rec.pr.number}: {rec.pr.url}")

    summary = (
        f"\n{len(records)} local patch{'es' if len(records) != 1 else ''}; "
        f"{sum(1 for r in records if r.can_drop_locally)} safe to drop."
    )
    out.append(summary)
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hermes-patch-status",
        description="Inspect local Hermes-agent patches and their upstream PR state.",
    )
    parser.add_argument(
        "--repo", type=Path, default=_DEFAULT_REPO,
        help=f"Path to the Hermes git checkout (default: {_DEFAULT_REPO})",
    )
    parser.add_argument(
        "--upstream-slug", default=_DEFAULT_UPSTREAM_SLUG,
        help=f"GitHub upstream slug (default: {_DEFAULT_UPSTREAM_SLUG})",
    )
    parser.add_argument(
        "--upstream-ref", default=_DEFAULT_UPSTREAM_REF,
        help=f"Upstream ref to diff against (default: {_DEFAULT_UPSTREAM_REF})",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Output as machine-readable JSON instead of a table",
    )
    parser.add_argument(
        "--urls", action="store_true",
        help="Also print PR URLs (table mode only)",
    )
    parser.add_argument(
        "--no-search", action="store_true",
        help="Disable subject-text PR search fallback for commits without #NNN refs",
    )
    parser.add_argument(
        "--author", default=None,
        help="GitHub login to narrow subject-search to (e.g. 'Kyzcreig')",
    )
    args = parser.parse_args(argv)

    if not args.repo.exists():
        print(f"error: repo not found: {args.repo}", file=sys.stderr)
        return 2

    try:
        from .core import search_pr_by_subject
        records = build_status_records(
            args.repo, args.upstream_slug,
            upstream_ref=args.upstream_ref,
            subject_searcher=None if args.no_search else search_pr_by_subject,
            author=args.author,
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps([r.to_dict() for r in records], indent=2))
    else:
        print(_render_table(records, show_url=args.urls), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
