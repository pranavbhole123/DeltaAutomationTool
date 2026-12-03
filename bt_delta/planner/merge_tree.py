"""Merge region-specific JSON files across two depot trees."""

import base64
import json
from ..content.json_ops import merge_missing, json_object

from ..content.encoding import decode


def merge_tree(planner, rule, step):
    """Pair files by their relative paths and add missing JSON files or keys across regions."""
    source_id, target_id = step["from"]["file"], step["to"]["file"]
    reference, inventory = planner.resolver.inventory(source_id)
    current, _ = planner.resolver.inventory(target_id)
    roots = planner.resolver.candidates(source_id)
    targets = planner.resolver.candidates(target_id)
    if len(roots) != 1 or len(targets) != 1:
        raise ValueError("Tree merge needs unique source/destination roots")
    root, dest = roots[0], targets[0]
    filename = (
        planner.catalog["files"][source_id]
        .get("filter", {})
        .get("basename", "selected JSON")
    )
    meta = step.get("inventory", {})
    label = meta.get("label", "Tree")
    planner.log(
        f"{label} discovery: {root}/...; {len(inventory)} files found; {len(reference)} named exactly {filename}."
    )
    selected = {r["depotFile"] for r in reference}
    # Look for region markers even in folders that lack the expected JSON file.
    regions = set()
    for record in inventory:
        path = record["depotFile"]
        directory, base = path.rsplit("/", 1)
        if base in meta.get("markers", []):
            regions.add(directory)
        if meta.get("filename_prefix") and base.startswith(meta["filename_prefix"]):
            regions.add(
                directory.rsplit("/", 1)[0]
                if directory.rsplit("/", 1)[-1].lower() in meta.get("parent_dirs", [])
                else directory
            )
    if inventory and not regions:
        regions.add(root)
    for region in sorted(regions):
        if any(p.startswith(region + "/") for p in selected):
            continue
        found = [r for r in inventory if r["depotFile"].startswith(region + "/")]
        for r in found:
            planner.log(
                f"{label} file found and skipped: {r['depotFile']} ({r.get('type', 'unknown')}); only {filename} is eligible."
            )
        planner.result(
            rule,
            "skipped",
            f"No {filename} anywhere under this reference region after searching its entire subtree; left untouched. Files found: "
            + ", ".join(
                r["depotFile"].rsplit("/", 1)[-1]
                + " ("
                + r.get("type", "unknown")
                + ")"
                for r in found
            ),
            [region, *[r["depotFile"] for r in found]],
        )
    changed = False
    for record in reference:
        src = record["depotFile"]
        dst = dest + src[len(root) :]
        planner.rule_paths.extend([src, dst])
        planner.log(f"{label} JSON file found: {src} ({record.get('type', 'text')}).")
        snap = planner.snapshot(src)
        content = base64.b64decode(snap["content"])
        reference_json = json_object(decode(content)[0])
        planner.record_preview(rule, target_id, dst, preview=content, reference=src)
        before = planner.snapshot(dst, optional=True)
        if before["revision"] is None:
            changed |= planner._write(dst, content, rule, file_type=snap["type"])
        else:
            text, encoding = planner._text(dst)
            merged, added = merge_missing(reference_json, json_object(text))
            if added:
                after = (
                    json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
                ).replace("\n", "\r\n" if "\r\n" in text else "\n")
                changed |= planner._write(dst, after, rule, encoding)
    for record in current:
        planner.log(
            f"{label} JSON file found: {record['depotFile']} ({record.get('type', 'text')})."
        )
    if not reference:
        return (
            "review",
            f"No {filename}: "
            + (
                f"Perforce returned no files for {root}/..."
                if not inventory
                else f"Perforce returned {len(inventory)} files for {root}/..., but none matched the exact filename {filename}"
            )
            + "; check exact depot/directory casing and selection.",
        )
    # Report files found only on the current side when the pack requests that information.
    expected = {dest + p[len(root) :] for p in selected}
    extras = {r["depotFile"] for r in current} - expected
    if extras and step.get("policy", {}).get("report_current_only"):
        planner.result(
            rule,
            "review",
            "Current-only files have no same-region reference; left untouched.",
            sorted(extras),
        )
        return (
            "change" if changed else "pass"
        ), "Reference regions processed; current-only files retained."
    return (
        "change" if changed else "pass"
    ), "Added missing JSON files/keys; existing values kept."
