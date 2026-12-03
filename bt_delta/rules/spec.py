"""Load rule packs and validate references and dependencies."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from .schema import SpecError, validate_document
from .step_validation import FORMATS, validate_step

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SPEC = ROOT / "checklist" / "slsi.json"
EXPRS = {
    "var",
    "input",
    "literal",
    "coalesce",
    "template",
    "lower",
    "strip",
    "last_digits",
    "regex",
    "assignment",
    "lookup",
    "if",
    "eq",
    "ne",
    "all",
    "any",
    "not",
    "present",
    "matches",
    "list",
    "log",
    "path_root",
    "file_text",
}




def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SpecError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def get_value(values, path, default=None):
    current = values
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def set_value(values, path, value):
    parts = path.split(".")
    for part in parts[:-1]:
        values = values.setdefault(part, {})
    values[parts[-1]] = value


def _regex(value, where):
    try:
        re.compile(value)
    except (re.error, TypeError) as exc:
        raise SpecError(f"{where}: invalid regex: {exc}") from exc


def input_order(spec):
    """Topological order for input-only defaults, independent of JSON key order."""
    ordered, active = [], set()

    def refs(value):
        if isinstance(value, dict):
            if "input" in value:
                yield value["input"]
            for key, child in value.items():
                if key != "literal":
                    yield from refs(child)
        elif isinstance(value, list):
            for child in value:
                yield from refs(child)

    def visit(name):
        if name in ordered:
            return
        if name in active:
            raise SpecError("Input dependency cycle at " + name)
        active.add(name)
        for dependency in refs(spec["inputs"][name].get("derive")):
            if dependency not in spec["inputs"]:
                raise SpecError("Unknown input: " + str(dependency))
            visit(dependency)
        active.remove(name)
        ordered.append(name)

    for name in spec["inputs"]:
        visit(name)
    return ordered


def _read_json(path, label):
    try:
        return json.loads(
            path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object
        )
    except (OSError, ValueError) as exc:
        raise SpecError(f"Cannot load {label} file {path}: {exc}") from exc


def validate_spec(spec):
    spec = copy.deepcopy(spec)
    if not isinstance(spec, dict) or spec.get("schema_version") != 2:
        raise SpecError(
            "Rule schema_version must be 2. See docs/rules.md for migration; legacy implicit defaults are not used."
        )

    validate_document(spec)
    if not all(
        isinstance(spec[key], str) and spec[key].strip() for key in ("id", "title")
    ):
        raise SpecError("id and title must be nonblank strings")
    for key in ("inputs", "sources", "files", "derive", "lookups"):
        spec.setdefault(key, {})
        if not isinstance(spec[key], dict):
            raise SpecError(f"{key}: expected an object")
    for name, field in spec["inputs"].items():
        if field["type"] not in (
            "string",
            "boolean",
            "path",
            "depot",
            "list",
            "choice",
        ):
            raise SpecError(f"inputs.{name}: unsupported type")
        if field["type"] == "choice" and not field.get("choices"):
            raise SpecError(f"inputs.{name}: choices must be nonempty")
        if "pattern" in field:
            _regex(field["pattern"], name)
        if "default" in field:
            value = field["default"]
            kind = field["type"]
            valid = (
                isinstance(value, bool)
                if kind == "boolean"
                else (
                    (isinstance(value, list) and all(isinstance(v, str) for v in value))
                    if kind == "list"
                    else isinstance(value, str)
                )
            )
            if not valid or (
                kind == "choice" and value and value not in field["choices"]
            ):
                raise SpecError(f"inputs.{name}: invalid default")
        if any(other.startswith(name + ".") for other in spec["inputs"]):
            raise SpecError("Overlapping input paths: " + name)
    for name, source in spec["sources"].items():
        if source["kind"] not in ("template", "depot_root"):
            raise SpecError(f"sources.{name}: unsupported source kind")
        if source["kind"] == "template" and source.get("input") not in spec["inputs"]:
            raise SpecError(f"sources.{name}: unknown template input")
        if source["kind"] == "depot_root" and "root" not in source:
            raise SpecError(f"sources.{name}: missing root")
    for name, file in spec["files"].items():
        if (
            file["source"] not in spec["sources"]
            or file["kind"] not in ("file", "tree")
            or file["format"] not in FORMATS
        ):
            raise SpecError(f"files.{name}: invalid source, kind, or format")
        if not isinstance(file["routes"], list) or not file["routes"]:
            raise SpecError(f"files.{name}: routes must be a nonempty list")
        for route in file["routes"]:
            kinds = sum(
                k in route
                for k in ("anchor_regex", "client_relative", "mapped_regex", "depot")
            )
            if kinds != 1:
                raise SpecError(f"files.{name}: each route needs one discovery method")
            for key in ("anchor_regex", "mapped_regex"):
                if key in route:
                    _regex(route[key], name)
    if not isinstance(spec["rules"], list):
        raise SpecError("rules: expected a list")
    ids = set()
    for rule in spec["rules"]:
        if rule["id"] in ids:
            raise SpecError("Duplicate rule ID: " + rule["id"])
        ids.add(rule["id"])
        if not isinstance(rule["steps"], list) or not rule["steps"]:
            raise SpecError(f"{rule['id']}: steps must be nonempty")
        for step in rule["steps"]:
            validate_step(rule["id"], step, spec)
    # Validate expression references and dependency cycles before network access.
    dependencies = {key: set() for key in spec["derive"]}
    file_dependencies = {key: set() for key in spec["files"]}

    def templates(value, deps=None):
        if isinstance(value, dict):
            for child in value.values():
                templates(child, deps)
        elif isinstance(value, list):
            for child in value:
                templates(child, deps)
        elif isinstance(value, str):
            for name in re.findall(r"\$\{([\w.]+)\}", value):
                if name not in spec["derive"]:
                    raise SpecError("Unknown template variable: " + name)
                if deps is not None:
                    deps.add("v:" + name)

    def visit(value, deps=None):
        if isinstance(value, list):
            for child in value:
                visit(child, deps)
        elif isinstance(value, dict):
            if set(value) == {"var"}:
                name = value["var"]
                if name not in spec["derive"]:
                    raise SpecError("Unknown derived variable: " + str(name))
                if deps is not None:
                    deps.add("v:" + name)
            if set(value) == {"input"} and value["input"] not in spec["inputs"]:
                raise SpecError("Unknown input: " + str(value["input"]))
            if set(value) in ({"file_text"}, {"assignment"}):
                name = value.get("file_text", value.get("assignment", {}).get("file"))
                if name not in spec["files"]:
                    raise SpecError("Unknown expression file: " + str(name))
                if deps is not None:
                    deps.add("f:" + name)
            if "lookup" in value and value["lookup"]["table"] not in spec["lookups"]:
                raise SpecError("Unknown lookup: " + value["lookup"]["table"])
            if "log" in value and value["log"]["input"] not in spec["inputs"]:
                raise SpecError("Unknown log input: " + value["log"]["input"])
            for name in ("regex", "log"):
                if set(value) == {name}:
                    data = value[name]
                    _regex(data["pattern"], name)
                    compiled = re.compile(data["pattern"])
                    group = data.get("group", 1)
                    if (
                        isinstance(group, int) and not 0 <= group <= compiled.groups
                    ) or (isinstance(group, str) and group not in compiled.groupindex):
                        raise SpecError("Unknown regex capture group: " + str(group))
            for key, child in value.items():
                if key == "literal":
                    # Literal JSON may itself contain keys such as input or var.
                    continue
                if (
                    key.endswith("pattern") or key.endswith("_regex") or key == "within"
                ) and isinstance(child, str):
                    _regex(child, key)
                if key.endswith("patterns") and isinstance(child, list):
                    for pattern in child:
                        _regex(pattern, key)
                if key == "captures":
                    for pattern in child.values():
                        _regex(pattern, key)
                        if re.compile(pattern).groups < 1:
                            raise SpecError("Block captures require capture group 1")
                visit(child, deps)
        elif isinstance(value, str):
            templates(value, deps)

    for key, value in spec.items():
        if key != "lookups":
            visit(value)
    for rule in spec["rules"]:
        for step in rule["steps"]:
            templates(step.get("literal"))
    for name, field in spec["inputs"].items():
        deps = set()
        visit(field.get("derive"), deps)
        visit(field.get("required_when"), deps)
        if deps:
            raise SpecError(
                "Input derivation/required_when must use inputs, not derived variables or depot files: "
                + name
            )
    input_order(spec)
    for key, item in spec["derive"].items():
        visit(item, dependencies[key])
    for key, item in spec["files"].items():
        visit(item, file_dependencies[key])
        visit(spec["sources"][item["source"]], file_dependencies[key])
    graph = {"v:" + k: v for k, v in dependencies.items()} | {
        "f:" + k: v for k, v in file_dependencies.items()
    }
    graph.update(
        {
            "r:" + r["id"]: {"r:" + x for x in r.get("depends_on", [])}
            for r in spec["rules"]
        }
    )
    visited, active = set(), set()

    def walk(key):
        if key not in graph:
            raise SpecError("Unknown dependency: " + key)
        if key in active:
            raise SpecError("Dependency cycle at " + key)
        if key in visited:
            return
        active.add(key)
        for child in graph[key]:
            walk(child)
        active.remove(key)
        visited.add(key)

    for key in graph:
        walk(key)

    def needs_file(keys):
        return any(k.startswith("f:") or needs_file(graph[k]) for k in keys)

    for name, source in spec["sources"].items():
        deps = set()
        visit(source, deps)
        if needs_file(deps):
            raise SpecError(
                "Source configuration must resolve before file reads: " + name
            )
    return spec


def load_spec(path=None, *, config=None):
    path = (
        Path(path or (config or {}).get("rules_file") or DEFAULT_SPEC)
        .expanduser()
        .resolve()
    )
    spec = _read_json(path, "rules")
    return validate_spec(spec)


def rule_source(rule):
    if "source" in rule:
        return rule["source"]
    p = rule.get("provenance", {})
    return (
        p.get("sheet", "") + ("!" + p["range"] if p.get("range") else "") or rule["id"]
    )
