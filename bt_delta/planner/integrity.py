"""Stable encoding and fingerprints shared by planning, review and apply."""

import hashlib
import json


def digest(value):
    """Return the SHA-256 fingerprint of the supplied bytes."""
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    """Serialize data consistently so dictionary key order does not change its fingerprint."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def seal(plan):
    """Store a fingerprint of the plan after all its checks and edits are collected."""
    plan.pop("digest", None)
    plan["digest"] = digest(canonical(plan))
    return plan


def verify_seal(plan):
    """Recompute the fingerprint and raise an error if the saved plan has changed."""
    body = {k: v for k, v in plan.items() if k != "digest"}
    if plan.get("digest") != digest(canonical(body)):
        raise ValueError(
            "Plan was modified or is corrupt. Generate and review a new plan."
        )


def decode(data):
    """Read UTF-8 text and remember its encoding so edits preserve a leading byte-order mark."""
    return data.decode("utf-8-sig"), (
        "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
    )
