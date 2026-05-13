"""hermes-patch-status: Inspect local Hermes-agent patches and their upstream PR state.

Reads `git log origin/main..main` on a Hermes checkout, parses each commit message
for an upstream PR number (`#NNN`), queries GitHub via the `gh` CLI for each PR's
state, and prints a status table. Useful for seeing at a glance which local patches
have landed upstream and can be dropped from the local stack.
"""

from __future__ import annotations

__version__ = "0.1.0"
