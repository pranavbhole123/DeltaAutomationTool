"""Dispatch each JSON operation and stage its result for review."""

import base64
import json
import xml.etree.ElementTree as ET
from ..content.operations import (
    select_actions,
    apply_actions,
    remove_content,
    blocks,
    xml_operation,
    xml_selected,
    selected_make_keys,
)
from ..content.json_ops import merge_missing, json_object
from ..resolver import DiscoveryMiss

from .integrity import decode
from .state import PlanState, RuleOutcome
from .sync_block import sync_block
from .merge_tree import merge_tree


class StepRunner(PlanState):
    """Use the run's files and evidence while carrying out individual rule steps."""

    def sync_block(self, rule, step):
        """Run the block operation with this plan's current file state."""
        return sync_block(self, rule, step)

    def merge_tree(self, rule, step):
        """Run the JSON tree operation with this plan's current file state."""
        return merge_tree(self, rule, step)

    def execute_step(self, rule, step):
        """Run one operation from a JSON rule and return its status and explanation."""
        # Expand run-specific values on a copy so the loaded JSON stays reusable.
        step = dict(step)
        for side in ("from", "to"):
            if side in step:
                file_id = step[side]["file"]
                if not self.values.condition(
                    self.catalog["files"][file_id].get("when", True)
                ):
                    raise RuleOutcome(
                        "skipped", "File condition is disabled: " + file_id
                    )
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
                step[key] = self.parameters(step[key])
        if "from" in step and "select" in step["from"]:
            step["from"] = dict(
                step["from"], select=self.parameters(step["from"]["select"])
            )
        op = step["op"]
        if op == "manual":
            return step.get("status", "manual"), self._message(step["message"])
        if op == "assert":
            if not self.values.condition(step["condition"]):
                raise RuleOutcome(
                    step.get("status", "blocked"), self._message(step["message"])
                )
            return "pass", "Declared precondition satisfied."
        # Presence checks only need a mapped path. Content reads start later for operations that need bytes.
        if op in ("file.exists", "path.assert"):
            try:
                path = self._file(step["to"]["file"])
            except DiscoveryMiss as exc:
                self._missing(step, "on_missing", str(exc))
            expected = self._message(step.get("assert_path", ""))
            if expected and expected not in path:
                return (
                    "review",
                    "Current path does not contain the mapped family " + expected,
                )
            return "pass", self._message(
                step.get("message", "Mapped current path exists.")
            )
        if (
            op == "json.merge_missing"
            and self.catalog["files"][step["from"]["file"]]["kind"] == "tree"
        ):
            return self.merge_tree(rule, step)
        if op == "block.sync":
            return self.sync_block(rule, step)
        source_id = step.get("from", {}).get("file")
        target_id = step.get("to", {}).get("file")
        source_path = None
        reference = ""
        if source_id:
            try:
                source_path = self._file(source_id, optional=True)
            except DiscoveryMiss as exc:
                self._missing(step, "on_source_missing", str(exc), "skip")
            if not source_path:
                self._missing(
                    step,
                    "on_source_missing",
                    "Absent in reference; no selected source content. Exact path(s) searched: "
                    + "; ".join(self.resolver.attempts.get(source_id, [])),
                    "skip",
                )
        if op in ("file.copy_if_missing", "tree.copy_missing"):
            return self._copy_missing(rule, step, source_id, target_id, source_path)
        if source_path:
            reference = decode(self.content(source_path))[0]
            self.log(
                f"{rule['id']}: reference source={source_path}; revision={self.snapshots[source_path]['revision']}"
            )
        select = step.get("from", {}).get("select", step.get("select", {}))
        if op in ("xml.verify", "xml.ensure") and not xml_selected(
            ET.fromstring(step.get("literal", reference)), select
        ):
            self._missing(
                step,
                "on_empty_selection",
                "Reference contains no selected XML entries; examples are not mandatory.",
                "skip",
            )
        # Only allow an absent destination when the rule explicitly permits creating it.
        create = step.get("policy", {}).get("on_target_missing") == "create"
        try:
            path = self._file(target_id, absent=create)
        except DiscoveryMiss as exc:
            self._missing(step, "on_target_missing", str(exc))
        text, encoding = self._text(path, create=create)
        select = step.get("from", {}).get("select", step.get("select", {}))
        literal = step.get("literal")
        if op in ("make.remove", "text.remove", "block.remove"):
            return self._remove(rule, step, op, select, target_id, path, text, encoding)
        if op in ("xml.verify", "xml.ensure"):
            return self._xml(
                rule,
                step,
                select,
                target_id,
                path,
                text,
                encoding,
                source_path,
                reference,
                literal,
            )
        if op == "json.merge_missing":
            return self._merge_json(
                rule, target_id, path, text, encoding, source_path, reference
            )
        return self._apply_actions(
            rule,
            step,
            op,
            select,
            target_id,
            path,
            text,
            encoding,
            source_path,
            reference,
            literal,
        )

    def _copy_missing(self, rule, step, source_id, target_id, source_path):
        """Pair each reference file with its destination. Stage a copy only for absent files."""
        sources = (
            [r["depotFile"] for r in source_path]
            if isinstance(source_path, list)
            else [source_path]
        )
        changed = False
        notes = []
        for src in sources:
            dst = self.resolver.paired(src, source_id, target_id, step.get("pairing"))
            self.rule_paths.extend([src, dst])
            snap = self.snapshot(src)
            content = base64.b64decode(snap["content"])
            self.record_preview(rule, target_id, dst, preview=content, reference=src)
            before = self.snapshot(dst, optional=True)
            if before["revision"] is not None:
                if before["sha256"] != snap["sha256"]:
                    notes.append(
                        "Current file differs from reference; existing file is preserved."
                    )
                continue
            changed |= self._write(dst, content, rule, file_type=snap["type"])
        return ("review" if notes else "change" if changed else "pass"), (
            "\n".join(notes)
            or (
                "Copy missing reference file."
                if changed
                else "Current and reference files are byte-for-byte identical; no change planned."
            )
        )

    def _remove(self, rule, step, op, select, target_id, path, text, encoding):
        """Remove the selected entries from the in-memory target and record a removal preview."""
        if op == "block.remove":
            found = blocks(text, step["block"])
            if len(found) > 1:
                raise ValueError("Ambiguous block removal")
            after = text
            for item in reversed(found):
                after = after[: item["start"]] + after[item["end"] :]
        else:
            after = remove_content(text, select, make=op == "make.remove")
        self.record_preview(rule, target_id, path, desired="absent")
        changed = self._write(path, after, rule, encoding)
        return ("change" if changed else "pass"), (
            "Remove selected content."
            if changed
            else "Selected content is already absent."
        )

    def _xml(
        self,
        rule,
        step,
        select,
        target_id,
        path,
        text,
        encoding,
        source_path,
        reference,
        literal,
    ):
        """Compare the selected XML elements. Only an ensure step may stage edited XML."""
        op = step["op"]
        spec_step = dict(step, select=select)
        xml_reference = literal if literal is not None else reference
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
            self._missing(
                step,
                "on_empty_selection",
                "Reference contains no selected XML entries; examples are not mandatory.",
                "skip",
            )
        if op == "xml.ensure":
            self.record_preview(
                rule,
                target_id,
                path,
                preview=preview,
                reference=source_path,
            )
        changed = (
            self._write(path, after, rule, encoding) if op == "xml.ensure" else False
        )
        return ("review" if notes else "change" if changed else "pass"), "\n".join(
            details
            + ([] if notes else ["Reference fields and minimum versions match."])
        )

    def _merge_json(
        self, rule, target_id, path, text, encoding, source_path, reference
    ):
        """Fill missing JSON keys and preserve the original bytes when nothing needs adding."""
        source = json_object(reference)
        after, added = merge_missing(source, json_object(text) if text.strip() else {})
        rendered = json.dumps(after, indent=2, ensure_ascii=False) + "\n"
        self.record_preview(
            rule,
            target_id,
            path,
            preview=reference,
            reference=source_path,
        )
        changed = self._write(
            path, rendered if added or not text.strip() else text, rule, encoding
        )
        return (
            "change" if changed else "pass"
        ), "Missing JSON keys added; existing values preserved."

    def _apply_actions(
        self,
        rule,
        step,
        op,
        select,
        target_id,
        path,
        text,
        encoding,
        source_path,
        reference,
        literal,
    ):
        """Select Make, init or text statements, preview them, then apply them to the current text."""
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
        for action in actions:
            for replacement in step.get("replacements", []):
                old, new = replacement["old"], self._message(replacement["new"])
                for key in ("commands", "lines"):
                    if key in action:
                        action[key] = [value.replace(old, new) for value in action[key]]
        for action in actions:
            if step.get("operator"):
                action["operator"] = step["operator"]

        def preview_log(notice):
            """Label messages from running selected actions against an empty preview."""
            message = notice if isinstance(notice, str) else notice["message"]
            self.log(
                f"{rule['id']}: empty-file preview: "
                + message.replace(
                    "whole current file; adding", "empty preview; adding"
                ).replace("current file", "empty preview")
            )

        # Build the inspection preview against an empty target first.
        empty = apply_actions("", actions, preview_log)
        if not empty:
            self._missing(
                step,
                "on_empty_selection",
                "Reference contains no matching selected statements; nothing is inserted.",
                "skip",
            )
        notes = []

        def report(notice):
            """Record the scan notice and forward review findings to the current check."""
            if isinstance(notice, str):
                self.log(f"{rule['id']}: current file: {notice}")
            else:
                self.presence_report(rule, path, review_notes=notes)(notice)

        # Now use the real target, including earlier proposed edits, to decide what actually changes.
        after = apply_actions(text, actions, report)
        self.record_preview(rule, target_id, path, preview=empty, reference=source_path)
        changed = self._write(path, after, rule, encoding)
        if step.get("policy", {}).get("report_current_only") and op == "make.values":
            # A section can contain arbitrary names and conditional flags, so
            # inspect selected identities rather than assuming one values action.
            extra = selected_make_keys(text, select) - selected_make_keys(
                empty, {"assignment_patterns": [".*"]}
            )
            if extra:
                notes.append(
                    "Current-only flags preserved for review: "
                    + ", ".join(sorted(extra))
                )
        return ("review" if notes else "change" if changed else "pass"), (
            (
                "\n".join(notes)
                + ("\nReference-selected edit proposed." if changed else "")
            )
            if notes
            else (
                "Reference-selected edit proposed."
                if changed
                else "Already match selected reference statements; no change planned. Other file content was not required to match."
            )
        )
