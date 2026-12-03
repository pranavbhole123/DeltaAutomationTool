"""Select, compare and update XML elements while retaining surrounding file content."""

import copy
from itertools import product
import xml.etree.ElementTree as ET
from xml.parsers import expat

from .operations import matches
from .transforms import TransformError, _newline


def xml_nodes(text):
    """ElementTree nodes plus exact UTF-8 spans; preserve all unrelated XML bytes."""
    root = ET.fromstring(text)
    raw = text.encode("utf-8")
    parser = expat.ParserCreate()
    spans = []
    stack = []

    def start(name, attrs):
        at = parser.CurrentByteIndex
        # Find > outside quotes.
        quote = None
        stop = at
        while stop < len(raw):
            c = raw[stop]
            if quote:
                if c == quote:
                    quote = None
            elif c in (34, 39):
                quote = c
            elif c == 62:
                break
            stop += 1
        item = [at, None, stop + 1, raw[at:stop].rstrip().endswith(b"/")]
        spans.append(item)
        stack.append(item)

    def end(name):
        item = stack.pop()
        at = parser.CurrentByteIndex
        item[1] = item[2] if item[3] else raw.index(b">", at) + 1

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(raw, True)
    nodes = {
        id(node): (
            len(raw[: span[0]].decode("utf-8")),
            len(raw[: span[1]].decode("utf-8")),
            len(raw[: span[2]].decode("utf-8")),
            span[3],
        )
        for node, span in zip(root.iter(), spans)
    }
    return root, nodes


def xml_field(node, path):
    if path == ".":
        return [(node.text or "").strip()]
    if path.startswith("@"):
        return [node.get(path[1:])]
    return [(e.text or "").strip() for e in node.findall(path)]


def xml_selected(root, select):
    nodes = root.findall(select.get("path", ".//*"))
    field = select.get("name_path")
    if field:
        nodes = [
            n
            for n in nodes
            if any(
                matches(v or "", select.get("names", []), select.get("patterns", []))
                for v in xml_field(n, field)
            )
        ]
    return nodes


def version_at_least(actual, minimum):
    try:
        a = tuple(int(p) for p in actual.split("."))
        b = tuple(int(p) for p in minimum.split("."))
        n = max(len(a), len(b))
        return a + (0,) * (n - len(a)) >= b + (0,) * (n - len(b))
    except (ValueError, AttributeError):
        return False


def compare_xml(reference, current, fields):
    differences = []
    for field in fields:
        path = field["path"]
        op = field.get("compare", "equal")
        if field.get("tuple"):

            def tuples(element):
                result = set()
                for node in element.findall(path):
                    result.update(
                        product(*(xml_field(node, p) or [None] for p in field["tuple"]))
                    )
                return result

            wanted, actual = tuples(reference), tuples(current)
        else:
            wanted, actual = xml_field(reference, path), xml_field(current, path)
        if op == "equal":
            ok = wanted == actual
        elif op == "subset":
            ok = set(wanted).issubset(actual)
        elif op == "minimum_version":
            ok = all(any(version_at_least(a, b) for a in actual) for b in wanted)
        else:
            raise TransformError("Unknown XML comparator: " + op)
        if not ok:
            differences.append(
                f"{path}: "
                + ("reference minimums=" if op == "minimum_version" else "reference=")
                + f"{wanted}, current={actual}"
            )
    return differences


def xml_operation(reference, current, step, *, details=None):
    details = [] if details is None else details
    source_root, source_spans = xml_nodes(reference)
    selected = xml_selected(source_root, step.get("select", {}))
    # Literal XML may be a complete document containing the selected elements.
    current_root, current_spans = xml_nodes(current)
    identity = step.get("identity", [])

    def key(node):
        return (
            tuple(tuple(xml_field(node, p)) for p in identity)
            if identity
            else (node.tag,)
        )

    source_keys = [key(n) for n in selected]
    if len(source_keys) != len(set(source_keys)):
        raise TransformError("Ambiguous XML source identities")
    targets = xml_selected(
        current_root,
        (
            dict(step.get("select", {}), names=[], patterns=[".*"])
            if step.get("select", {}).get("name_path")
            else step.get("select", {})
        ),
    )
    edits = []
    notes = []
    missing = []
    for node in selected:
        found = [n for n in targets if key(n) == key(node)]
        if len(found) > 1:
            raise TransformError("Ambiguous XML target identity: " + str(key(node)))
        a, b, _, _ = source_spans[id(node)]
        snippet = reference[a:b]
        if not found:
            if step["op"] == "xml.ensure":
                missing.append(snippet)
            else:
                notes.append("Absent in current XML: " + str(key(node)))
            details.append(
                (
                    "ADD: "
                    if step["op"] == "xml.ensure"
                    else "REVIEW: Absent in current XML: "
                )
                + str(key(node))
            )
            continue
        differences = compare_xml(node, found[0], step.get("fields", []))
        if not step.get("fields") and xml_canonical(node) != xml_canonical(found[0]):
            differences = ["element differs from required content"]
        if differences:
            policy = step.get("policy", {}).get("on_value_difference", "review")
            if step["op"] == "xml.ensure" and policy == "replace":
                a, b, _, _ = current_spans[id(found[0])]
                edits.append((a, b, snippet))
                status = "CHANGE"
            elif step["op"] == "xml.ensure" and policy == "preserve":
                status = "PRESERVED"
            else:
                status = "REVIEW"
                notes.append(str(key(node)) + ": " + "; ".join(differences))
            details.append(
                status + ": " + str(key(node)) + ": " + "; ".join(differences)
            )
        else:
            details.append(
                "PASS: "
                + str(key(node))
                + "; format="
                + str(node.get("format", ""))
                + "; selected fields match."
            )
    if missing:
        parent = step.get("parent", ".")
        parents = [current_root] if parent == "." else current_root.findall(parent)
        if len(parents) != 1:
            raise TransformError("Ambiguous XML insertion parent")
        node = parents[0]
        a, b, opening, self_closed = current_spans[id(node)]
        nl = _newline(current)
        snippets = nl.join(
            "    " + x.replace("\r\n", "\n").replace("\n", nl) for x in missing
        )
        if self_closed:
            prefix = current[a:opening]
            edits.append(
                (a, b, prefix[:-2] + ">" + nl + snippets + nl + "</" + node.tag + ">")
            )
        else:
            closing = current.rfind("</", opening, b)
            edits.append((closing, closing, snippets + nl))
    for a, b, replacement in sorted(edits, reverse=True):
        current = current[:a] + replacement + current[b:]
    ET.fromstring(current)
    # Preview is a valid document containing only selected requirements.
    preview = xml_preview(source_root, selected) if selected else ""
    return current, preview, notes


def xml_preview(root, selected):
    """Keep selected subtrees and their ancestor paths in a valid document."""
    selected_ids = {id(node) for node in selected}

    def prune(node):
        if id(node) in selected_ids:
            result = copy.deepcopy(node)
            result.tail = None
            return result
        children = [
            child for original in node if (child := prune(original)) is not None
        ]
        if not children and node is not root:
            return None
        result = ET.Element(node.tag, node.attrib)
        result.extend(children)
        return result

    return ET.tostring(prune(root), encoding="unicode") + "\n"


def xml_canonical(node):
    return (
        node.tag,
        tuple(sorted(node.attrib.items())),
        (node.text or "").strip(),
        tuple(xml_canonical(c) for c in node),
    )
