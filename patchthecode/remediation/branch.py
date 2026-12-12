"""Deterministic branch names for proposed fixes.

The name is stable for a given incident + diff (so retries reuse it) but
includes a short diff digest, so re-investigating a rejected fix with a new
diff gets a fresh branch instead of colliding with the old PR branch.
"""

from __future__ import annotations

import hashlib


def branch_name(incident_id: str, diff: str | None) -> str:
    """Return the head branch for a proposed fix."""
    slug = incident_id.replace("/", "-")[-20:]
    if diff:
        digest = hashlib.sha256(diff.encode("utf-8")).hexdigest()[:8]
        return f"patchthecode/{slug}-{digest}"
    return f"patchthecode/{slug}"
