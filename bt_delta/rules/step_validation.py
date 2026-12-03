"""Check operation-specific constraints after validating the JSON structure."""

import xml.etree.ElementTree as ET

from .schema import SpecError

FORMATS = {"text", "make", "init", "xml", "json", "binary"}


def validate_step(rule_id, step, spec):
    op = step["op"]
    if "literal" in step:
        literal = step["literal"]
        if op in ("make.ensure", "make.values") and (
            not isinstance(literal, dict)
            or any(not isinstance(v, (str, int, float, bool)) for v in literal.values())
        ):
            raise SpecError(
                rule_id + ": literal must map assignment names to scalar values"
            )
        if op in (
            "text.ensure",
            "make.packages",
            "make.includes",
            "init.ensure",
        ) and (
            not isinstance(literal, list)
            or any(not isinstance(v, str) for v in literal)
        ):
            raise SpecError(rule_id + ": literal must be a list of strings")
        if op.startswith("xml."):
            try:
                ET.fromstring(literal)
            except (ET.ParseError, TypeError) as exc:
                raise SpecError(
                    rule_id + ": literal must be a complete XML document"
                ) from exc
    select = step.get("from", {}).get("select", step.get("select", {}))
    if "select" in step and "select" in step.get("from", {}):
        raise SpecError(rule_id + ": declare select once, on the step or its source")
    if op == "init.ensure" and "literal" in step and not select.get("event"):
        raise SpecError(rule_id + ": literal init commands need an event")
    if op.startswith("xml."):
        if not select:
            raise SpecError(rule_id + ": XML selection is required")
        if (select.get("names") or select.get("patterns")) and not select.get(
            "name_path"
        ):
            raise SpecError(rule_id + ": XML name selection needs name_path")
        if not step.get("identity"):
            raise SpecError(rule_id + ": XML identity must be nonempty")
        for path in [select.get("path", "."), step.get("parent", ".")] + [
            f["path"] for f in step.get("fields", [])
        ]:
            try:
                if not path.startswith("@"):
                    ET.Element("root").findall(path)
            except (SyntaxError, TypeError, KeyError) as exc:
                raise SpecError(
                    rule_id + ": invalid supported XML path: " + path
                ) from exc
    if (
        op == "make.remove"
        and (select.get("member_names") or select.get("member_patterns"))
        and not select.get("variable")
    ):
        raise SpecError(rule_id + ": member removal needs variable")
    for name in ("reference", "current"):
        if (
            name in step.get("related", {})
            and step["related"][name] not in spec["files"]
        ):
            raise SpecError(rule_id + ": unknown related file " + step["related"][name])
    if op in (
        "make.content",
        "make.ensure",
        "make.values",
        "make.packages",
        "make.includes",
        "init.ensure",
        "text.ensure",
        "xml.ensure",
        "xml.verify",
    ):
        if ("from" in step) == ("literal" in step):
            raise SpecError(rule_id + ": choose exactly one of from or literal")
        if "literal" not in step and not step.get(
            "select", step.get("from", {}).get("select")
        ):
            raise SpecError(rule_id + ": an explicit selector is required")
    if op == "make.content" and ("from" not in step or "literal" in step):
        raise SpecError(rule_id + ": make.content requires a reference source")
    if op == "tree.copy_missing" and step.get("pairing", {}).get("method") not in (
        "tree_relative",
        "view_relative",
    ):
        raise SpecError(rule_id + ": tree copy needs an explicit pairing")
    if op == "block.sync" and not all(
        step["block"].get(k) for k in ("identity", "compare")
    ):
        raise SpecError(rule_id + ": block.sync needs identity and compare fields")
    for side in ("from", "to"):
        if side in step:
            if step[side]["file"] not in spec["files"]:
                raise SpecError(f"{rule_id}: unknown file {step[side]['file']}")
    for side in ("from", "to"):
        if side not in step:
            continue
        f = spec["files"][step[side]["file"]]
        if (
            side == "to"
            and op not in ("file.exists", "path.assert", "xml.verify")
            and spec["sources"][f["source"]]["role"] != "current"
        ):
            raise SpecError(rule_id + ": write destinations must use a current source")
        expected = op.split(".")[0]
        if (
            expected in FORMATS
            and f["format"] != expected
            and not (expected == "text" and f["format"] == "make")
        ):
            raise SpecError(
                rule_id + ": operation format differs from " + step[side]["file"]
            )
        if (
            op in ("file.exists", "path.assert", "file.copy_if_missing")
            and f["kind"] != "file"
        ):
            raise SpecError(rule_id + ": operation requires a single file")
        if op == "tree.copy_missing" and f["kind"] != "tree":
            raise SpecError(rule_id + ": operation requires trees")
    if (
        op == "json.merge_missing"
        and spec["files"][step["from"]["file"]]["kind"]
        != spec["files"][step["to"]["file"]]["kind"]
    ):
        raise SpecError(rule_id + ": JSON merge requires matching file/tree kinds")
    if "policy" in step:
        # Never accept a policy that this operation would silently ignore.
        policies = {
            "file.copy_if_missing": {"on_source_missing"},
            "tree.copy_missing": {"on_source_missing"},
            "file.exists": {"on_missing"},
            "path.assert": {"on_missing"},
            "block.sync": {"on_source_missing", "on_empty_selection"},
            "block.remove": {"on_target_missing"},
            "make.remove": {"on_target_missing"},
            "text.remove": {"on_target_missing"},
            "json.merge_missing": {"on_source_missing", "on_target_missing"},
        }
        content_ops = {
            "make.content",
            "make.ensure",
            "make.values",
            "make.packages",
            "make.includes",
            "text.ensure",
            "init.ensure",
            "xml.ensure",
            "xml.verify",
        }
        allowed = set(policies.get(op, ()))
        if (
            op == "json.merge_missing"
            and spec["files"][step["from"]["file"]]["kind"] == "tree"
        ):
            allowed = {"report_current_only"}
        if op in content_ops:
            allowed.update(
                ("on_source_missing", "on_target_missing", "on_empty_selection")
            )
        if op in (
            "make.content",
            "make.ensure",
            "make.values",
            "text.ensure",
            "xml.ensure",
        ):
            allowed.add("on_value_difference")
        if op == "init.ensure":
            allowed.add("context_patterns")
        if op == "make.values":
            allowed.add("report_current_only")
        unknown = step["policy"].keys() - allowed
        if unknown:
            raise SpecError(
                f"{rule_id}: unsupported policy for {op}: {sorted(unknown)}"
            )
