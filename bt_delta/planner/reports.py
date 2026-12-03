"""Save a completed plan and format the detailed and compact review outputs."""

import json
from pathlib import Path
from ..excel_report import save_excel_report
from ..resolver import relative_for
from ..perforce import MappingError, parse_view

from .integrity import verify_seal


def save_plan(plan, directory):
    """Verify the plan and save its JSON, detailed text, preview text and Excel summary."""
    verify_seal(plan)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "plan.json"
    output.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    (directory / "plan.txt").write_text(summary(plan), encoding="utf-8")
    (directory / "empty-file-previews.txt").write_text(
        preview_summary(plan), encoding="utf-8"
    )
    save_excel_report(plan, directory / "summary.xlsx")
    return output


def summary(plan):
    """Build the detailed report with resolved values, check reasons, evidence paths and diffs."""
    counts = {
        status: sum(c["status"] == status for c in plan["checks"])
        for status in ("pass", "change", "blocked", "review", "manual", "skipped")
    }
    lines = [
        plan.get("title", "Delta plan"),
        f"Plan: {plan['digest']}",
        f"Mode: {plan['mode']}",
        f"Source: {plan['source']}",
        f"Files to change: {len(plan['changes'])}; checks: {counts}",
        (
            "Approval applies only to these exact changes. BLOCKED checks stay untouched and are reported after apply. Creates a pending changelist; never shelves or submits."
        ),
        "",
    ]
    lines.append(
        "Resolved inputs: "
        + json.dumps(plan.get("variables", plan.get("config", {})), ensure_ascii=False)
    )
    selection = plan.get("review_selection")
    if selection:
        lines.extend(
            [
                "",
                "Reviewer selection from plan: " + selection["source_plan_digest"],
                "Check results below describe the original generated plan; rules were not rerun after selection.",
                "Only the selected diffs in this plan will be applied.",
            ]
        )
        for file in selection["files"]:
            lines.append(file["path"])
            for key, label in (("included", "INCLUDE"), ("excluded", "EXCLUDE")):
                lines.extend(
                    f"  {label} [{item['id']}]: {item['label']}" for item in file[key]
                )
    for check in plan["checks"]:
        lines.extend(
            [
                "",
                f"[{check['status'].upper()}] {check['title']} ({check['source']})",
                check["message"],
                *check["paths"],
            ]
        )
    for change in plan["changes"]:
        lines.extend(
            [
                "",
                "=" * 72,
                f"{'ADD' if change['revision'] is None else 'EDIT'} {change['path']}",
                (
                    f"Workspace file: {change['local_path']}"
                    if change["local_path"]
                    else "Comparison only; no local workspace target required."
                ),
                "Checklist: " + ", ".join(change["sources"]),
                change["diff"],
            ]
        )
    return "\n".join(lines) + "\n"


def compact_summary(plan):
    """Approval view: statuses and filenames, followed by exact proposed diffs."""
    views = [
        (plan.get("source_roles", {}).get(key, key.split(".")[0]), parse_view(spec))
        for key, spec in plan.get("templates", {}).items()
    ]
    # Start with evidence collected during planning. Template mappings can fill in roles for other paths.
    known_roles = {}
    for preview in plan.get("previews", []):
        for key, role in (("reference_path", "reference"), ("target_path", "current")):
            if preview.get(key):
                known_roles.setdefault(preview[key], set()).add(role)
    for check in plan.get("checks", []):
        for item in check.get("evidence", []):
            known_roles.setdefault(item["path"], set()).add(item["role"])
    for change in plan["changes"]:
        known_roles.setdefault(change["path"], set()).add("current")

    def roles_for(path):
        """Identify which template roles cover a path so the review displays it on the correct side."""
        roles = set(known_roles.get(path, ()))
        for role, view in views:
            try:
                relative_for(view, path)
            except MappingError:
                continue
            roles.add(role)
        for source, root in plan.get("source_roots", {}).items():
            if path.startswith(root + "/"):
                roles.add(plan.get("source_roles", {}).get(source, "unknown"))
        return roles

    lines = []
    if plan.get("review_selection"):
        lines.extend(
            [
                "Only checked edits are included below.",
                "Check statuses describe the original plan; selection does not rerun the checks.",
                "",
            ]
        )
    for check in plan["checks"]:
        lines.append(
            f"[{check['status'].upper()}] {check['title']} ({check['source']})"
        )
        files = {"reference": [], "current": [], "unknown": []}
        for path in dict.fromkeys(check.get("paths", [])):
            for role in roles_for(path) or {"unknown"}:
                files[role].append(path.rsplit("/", 1)[-1])
        for role, label in (("reference", "Reference"), ("current", "Current")):
            lines.append(f"  {label}: " + (", ".join(files[role]) or "—"))
        if files["unknown"]:
            lines.append("  Unresolved role: " + ", ".join(files["unknown"]))
        lines.append("")
    lines.append("PROPOSED EDITS")
    if not plan["changes"]:
        lines.append("None.")
    for change in plan["changes"]:
        lines.extend(
            [
                "",
                f"{'ADD' if change['revision'] is None else 'EDIT'} {change['path']}",
                change["diff"],
            ]
        )
    return "\n".join(lines) + "\n"


def preview_summary(plan):
    """Format the reference snippets and empty-file previews for inspection."""
    lines = [
        "Empty-file and reference-source previews",
        "Inspection only: these previews are not workspace files and are never applied directly.",
        "Each section shows what one rule sees or would construct if its current target were empty.",
    ]
    previews = plan.get("previews", [])
    if not previews:
        lines.extend(["", "No preview content was available for this plan."])
    for item in previews:
        lines.extend(
            [
                "",
                "=" * 80,
                f"{item['title']} ({item['source']})",
                f"Target: {item['target_path']}",
            ]
        )
        if item.get("reference_path"):
            lines.append(f"Reference: {item['reference_path']}")
        if item.get("note"):
            lines.append("Meaning: " + item["note"])
        lines.extend(["-" * 80, item.get("content", "")])
    return "\n".join(lines).rstrip() + "\n"
