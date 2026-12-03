"""Dispatch each JSON operation and stage its result for review."""

import base64
import json
import xml.etree.ElementTree as ET
from ..content.operations import (
    select_actions,
    apply_actions,
    remove_content,
    blocks,
    selected_make_keys,
)
from ..content.xml_ops import xml_operation, xml_selected
from ..content.json_ops import merge_missing, json_object
from ..resolver import DiscoveryMiss

from ..content.encoding import decode
from .state import RuleOutcome
from .sync_block import sync_block
from .merge_tree import merge_tree


def execute_step(planner, rule, step):
    """Expand this step’s inputs and call the handler registered for its JSON name."""
    step = dict(step)
    for side in ("from", "to"):
        if side in step:
            file_id = step[side]["file"]
            if not planner.values.condition(
                planner.catalog["files"][file_id].get("when", True)
            ):
                raise RuleOutcome("skipped", "File condition is disabled: " + file_id)
    for key in (
        "select",
        "literal",
        "fields",
        "identity",
        "parent",
        "root",
        "block",
    ):
        if key in step:
            step[key] = planner.parameters(step[key])
    if "from" in step and "select" in step["from"]:
        step["from"] = dict(
            step["from"], select=planner.parameters(step["from"]["select"])
        )
    return HANDLERS[step["op"]](planner, rule, step)


def manual(planner, rule, step):
    """Return the message for a human check."""
    return step.get("status", "manual"), planner._message(step["message"])


def check_condition(planner, rule, step):
    """Evaluate an assertion declared by the pack."""
    if not planner.values.condition(step["condition"]):
        raise RuleOutcome(
            step.get("status", "blocked"), planner._message(step["message"])
        )
    return "pass", "Declared precondition satisfied."


def check_path(planner, rule, step):
    """Find a mapped file and optionally check its path."""
    try:
        path = planner._file(step["to"]["file"])
    except DiscoveryMiss as exc:
        planner._missing(step, "on_missing", str(exc))
    expected = planner._message(step.get("assert_path", ""))
    if expected and expected not in path:
        return (
            "review",
            "Current path does not contain the mapped family " + expected,
        )
    return "pass", planner._message(step.get("message", "Mapped current path exists."))


def source_file(planner, step):
    """Locate an optional reference. Use the rule’s policy when a requested file is missing."""
    source_id = step.get("from", {}).get("file")
    if source_id is None:
        return None
    try:
        path = planner._file(source_id, optional=True)
    except DiscoveryMiss as exc:
        planner._missing(step, "on_source_missing", str(exc), "skip")
    if not path:
        tried = "; ".join(planner.resolver.attempts.get(source_id, []))
        planner._missing(
            step,
            "on_source_missing",
            "Absent in reference; no selected source content. Exact path(s) searched: "
            + tried,
            "skip",
        )
    return path


def read_reference(planner, rule, step):
    path = source_file(planner, step)
    if path is None:
        return None, ""
    text, _ = decode(planner.content(path))
    revision = planner.snapshots[path]["revision"]
    planner.log(f"{rule['id']}: reference source={path}; revision={revision}")
    return path, text


def read_target(planner, step):
    """Load the latest proposed text and preserve its original encoding."""
    create = step.get("policy", {}).get("on_target_missing") == "create"
    target_id = step["to"]["file"]
    try:
        path = planner._file(target_id, absent=create)
    except DiscoveryMiss as exc:
        planner._missing(step, "on_target_missing", str(exc))
    text, encoding = planner._text(path, create=create)
    return target_id, path, text, encoding


def selector(step):
    return step.get("from", {}).get("select", step.get("select", {}))


def copy_missing(planner, rule, step):
    """Copy missing reference files to their paired destinations."""
    source_id, target_id = step["from"]["file"], step["to"]["file"]
    source_path = source_file(planner, step)
    sources = (
        [r["depotFile"] for r in source_path]
        if isinstance(source_path, list)
        else [source_path]
    )
    changed = False
    notes = []
    for src in sources:
        dst = planner.resolver.paired(src, source_id, target_id, step.get("pairing"))
        planner.rule_paths.extend([src, dst])
        snap = planner.snapshot(src)
        content = base64.b64decode(snap["content"])
        planner.record_preview(rule, target_id, dst, preview=content, reference=src)
        before = planner.snapshot(dst, optional=True)
        if before["revision"] is not None:
            if before["content"] != snap["content"]:
                notes.append(
                    "Current file differs from reference; existing file is preserved."
                )
            continue
        changed |= planner._write(dst, content, rule, file_type=snap["type"])
    return ("review" if notes else "change" if changed else "pass"), (
        "\n".join(notes)
        or (
            "Copy missing reference file."
            if changed
            else "Current and reference files are byte-for-byte identical; no change planned."
        )
    )


def remove(planner, rule, step):
    """Remove selected statements or a matching block."""
    op, select = step["op"], selector(step)
    target_id, path, text, encoding = read_target(planner, step)
    if op == "block.remove":
        found = blocks(text, step["block"])
        if len(found) > 1:
            raise ValueError("Ambiguous block removal")
        after = text
        for item in reversed(found):
            after = after[: item["start"]] + after[item["end"] :]
    else:
        after = remove_content(text, select, make=op == "make.remove")
    planner.record_preview(rule, target_id, path, desired="absent")
    changed = planner._write(path, after, rule, encoding)
    return ("change" if changed else "pass"), (
        "Remove selected content." if changed else "Selected content is already absent."
    )


def xml(planner, rule, step):
    """Check selected XML entries and stage edits for xml.ensure."""
    source_path, reference = read_reference(planner, rule, step)
    select, literal = selector(step), step.get("literal")
    op = step["op"]
    spec_step = dict(step, select=select)
    xml_reference = literal if literal is not None else reference
    if not xml_selected(ET.fromstring(xml_reference), select):
        planner._missing(
            step,
            "on_empty_selection",
            "Reference contains no selected XML entries; examples are not mandatory.",
            "skip",
        )
    target_id, path, text, encoding = read_target(planner, step)
    if not text:
        if not step.get("root"):
            raise ValueError("Creating an XML document requires an explicit root")
        root = step.get("root") or ET.fromstring(xml_reference).tag
        text = "<" + root + "/>"
    details = []
    after, preview, notes = xml_operation(
        xml_reference, text, spec_step, details=details
    )
    if not preview:
        planner._missing(
            step,
            "on_empty_selection",
            "Reference contains no selected XML entries; examples are not mandatory.",
            "skip",
        )
    if op == "xml.ensure":
        planner.record_preview(
            rule,
            target_id,
            path,
            preview=preview,
            reference=source_path,
        )
    changed = (
        planner._write(path, after, rule, encoding) if op == "xml.ensure" else False
    )
    return ("review" if notes else "change" if changed else "pass"), "\n".join(
        details + ([] if notes else ["Reference fields and minimum versions match."])
    )


def merge_json(planner, rule, step):
    """Merge missing keys in one JSON file or a tree of JSON files."""
    if planner.catalog["files"][step["from"]["file"]]["kind"] == "tree":
        return merge_tree(planner, rule, step)
    source_path, reference = read_reference(planner, rule, step)
    target_id, path, text, encoding = read_target(planner, step)
    source = json_object(reference)
    after, added = merge_missing(source, json_object(text) if text.strip() else {})
    rendered = json.dumps(after, indent=2, ensure_ascii=False) + "\n"
    planner.record_preview(
        rule,
        target_id,
        path,
        preview=reference,
        reference=source_path,
    )
    changed = planner._write(
        path, rendered if added or not text.strip() else text, rule, encoding
    )
    return (
        "change" if changed else "pass"
    ), "Missing JSON keys added; existing values preserved."


def apply_actions_step(planner, rule, step):
    """Select Make, init or text entries, preview them, and stage the resulting edits."""
    source_path, reference = read_reference(planner, rule, step)
    target_id, path, text, encoding = read_target(planner, step)
    op, select, literal = step["op"], selector(step), step.get("literal")
    actions = select_actions(
        op,
        reference,
        select,
        literal,
        step.get("policy", {}).get("context_patterns", []),
    )
    difference = step.get("policy", {}).get("on_value_difference", "replace")
    for action in actions:
        action["on_value_difference"] = difference
        for replacement in step.get("replacements", []):
            old, new = replacement["old"], planner._message(replacement["new"])
            for key in ("commands", "lines"):
                if key in action:
                    action[key] = [value.replace(old, new) for value in action[key]]
        if step.get("operator"):
            action["operator"] = step["operator"]

    def preview_log(notice):
        """Label messages from running selected actions against an empty preview."""
        message = notice if isinstance(notice, str) else notice["message"]
        planner.log(
            f"{rule['id']}: empty-file preview: "
            + message.replace(
                "whole current file; adding", "empty preview; adding"
            ).replace("current file", "empty preview")
        )

    # Build the inspection preview against an empty target first.
    empty = apply_actions("", actions, preview_log)
    if not empty:
        planner._missing(
            step,
            "on_empty_selection",
            "Reference contains no matching selected statements; nothing is inserted.",
            "skip",
        )
    notes = []

    def report(notice):
        """Record the scan notice and forward review findings to the current check."""
        if isinstance(notice, str):
            planner.log(f"{rule['id']}: current file: {notice}")
        else:
            planner.presence_report(rule, path, review_notes=notes)(notice)

    # Now use the real target, including earlier proposed edits, to decide what actually changes.
    after = apply_actions(text, actions, report)
    planner.record_preview(rule, target_id, path, preview=empty, reference=source_path)
    changed = planner._write(path, after, rule, encoding)
    if step.get("policy", {}).get("report_current_only") and op == "make.values":
        # A section can contain arbitrary names and conditional flags, so
        # inspect selected identities rather than assuming one values action.
        extra = selected_make_keys(text, select) - selected_make_keys(
            empty, {"assignment_patterns": [".*"]}
        )
        if extra:
            notes.append(
                "Current-only flags preserved for review: " + ", ".join(sorted(extra))
            )
    if notes:
        if changed:
            notes.append("Reference-selected edit proposed.")
        return "review", "\n".join(notes)
    if changed:
        return "change", "Reference-selected edit proposed."
    return "pass", (
        "Already match selected reference statements; no change planned. "
        "Other file content was not required to match."
    )



# Each rule operation has exactly one entry point. Shared handlers cover related formats.
HANDLERS = {
    "assert": check_condition,
    "block.remove": remove,
    "block.sync": sync_block,
    "file.copy_if_missing": copy_missing,
    "file.exists": check_path,
    "init.ensure": apply_actions_step,
    "json.merge_missing": merge_json,
    "make.content": apply_actions_step,
    "make.ensure": apply_actions_step,
    "make.includes": apply_actions_step,
    "make.packages": apply_actions_step,
    "make.remove": remove,
    "make.values": apply_actions_step,
    "manual": manual,
    "path.assert": check_path,
    "text.ensure": apply_actions_step,
    "text.remove": remove,
    "tree.copy_missing": copy_missing,
    "xml.ensure": xml,
    "xml.verify": xml,
}
