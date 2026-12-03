"""Match and synchronize a reference filter block."""

import re
from ..rules.spec import get_value, set_value
from ..content.operations import blocks
from ..resolver import DiscoveryMiss

from ..content.encoding import decode
from .state import RuleOutcome


def sync_block(planner, rule, step):
    """Choose one reference block, verify its related files and stage the matching target block."""
    source_id, target_id = step["from"]["file"], step["to"]["file"]
    try:
        src = planner._file(source_id, optional=True)
    except DiscoveryMiss as exc:
        planner._missing(step, "on_source_missing", str(exc), "skip")
    if not src:
        planner._missing(
            step,
            "on_source_missing",
            "Absent in reference. Exact path(s) searched: "
            + "; ".join(planner.resolver.attempts.get(source_id, [])),
            "skip",
        )
    reference = decode(planner.content(src))[0]
    definition, choice = step["block"], step["choose"]
    all_blocks = blocks(reference, definition)
    if not all_blocks:
        planner._missing(
            step,
            "on_empty_selection",
            "Reference has no recognized copy block; no default filter is imposed.",
            "skip",
        )
    # Use the requested block or the pack’s prefix to narrow the reference candidates.
    requested = planner.values.eval(choice.get("input"))
    prefix = planner.values.eval(choice.get("prefix"))
    candidates = (
        [b for b in all_blocks if b[choice["field"]] == requested]
        if requested
        else [
            b
            for b in all_blocks
            if str(b[choice["field"]]).lower().startswith(str(prefix or "").lower())
        ]
    )
    if (
        not requested
        and not candidates
        and choice.get("single_fallback")
        and len(all_blocks) == 1
    ):
        candidates = all_blocks
    if len(candidates) != 1:
        raise ValueError(
            "Cannot uniquely infer selected block: "
            + ", ".join(str(b[choice["field"]]) for b in all_blocks)
        )
    selected = candidates[0]
    members = planner.values.eval(choice.get("required_members")) or []
    if members:
        patterns = selected[choice["members_field"]]
        if any(
            not any(re.fullmatch(re.escape(p).replace("%", ".*"), v) for p in patterns)
            for v in members
        ):
            raise ValueError("Selected copy filter does not cover requested members")
    for key, target in choice.get("export", {}).items():
        if not get_value(planner.config, target):
            set_value(planner.config, target, selected[key])
    # Some blocks refer to companion files. Check the declared paths before copying the block.
    related = step.get("related", {})
    eligible = []
    for role in ("reference", "current"):
        if role not in related:
            continue
        file_id = related[role]
        records = planner._file(file_id, optional=True)
        eligible = [
            r["depotFile"]
            for r in records
            if r["depotFile"].lower().endswith(related.get("suffix", "").lower())
        ]
        if not eligible:
            raise RuleOutcome(
                "skipped" if role == "reference" else "review",
                f"Couldn't find {related.get('suffix', 'matching')} files in {role} folder. Searched: "
                + "; ".join(planner.resolver.attempts[file_id])
                + ". Files found: "
                + ", ".join(r["depotFile"] for r in records),
            )
        if related.get("snapshot"):
            for path in eligible:
                planner.snapshot(path)
    # Use the identity from the rule to find the corresponding block in the destination.
    dst = planner._file(target_id)
    text, encoding = planner._text(dst)
    identity = definition["identity"]
    found = [b for b in blocks(text, definition) if b[identity] == selected[identity]]
    if len(found) > 1:
        raise ValueError("Current file has duplicate matching filter blocks")
    replacement = (
        selected["text"]
        .replace("\r\n", "\n")
        .replace("\n", "\r\n" if "\r\n" in text else "\n")
    )
    if found:
        block = found[0]
        changed = any(block[k] != selected[k] for k in definition["compare"])
        after = (
            text[: block["start"]] + replacement + text[block["end"] :]
            if changed
            else text
        )
    else:
        marker = definition.get("unrecognized_marker", "")
        for key, value in selected.items():
            marker = marker.replace("{" + key + "}", str(value))
        if marker and marker in text:
            raise ValueError(
                "Current file mentions selected content in an unrecognized block"
            )
        after = (
            text
            + ("" if not text or text.endswith("\n") else "\n")
            + replacement
            + "\n"
        )
    planner.record_preview(
        rule, target_id, dst, preview=selected["text"] + "\n", reference=src
    )
    planner.previews[-1]["note"] += " Files verified: " + ", ".join(
        eligible if related else []
    )
    changed = planner._write(dst, after, rule, encoding)
    return ("change" if changed else "pass"), "Folder " + str(
        selected[identity]
    ) + ": reference copy filter " + (
        "will be added/updated." if changed else "already matches."
    )
