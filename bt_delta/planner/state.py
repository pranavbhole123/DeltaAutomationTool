"""In-memory files, evidence and previews shared by the rules in one run."""

import base64
import difflib
import json
import uuid
from ..rules.spec import load_spec, validate_spec
from ..rules.expressions import Values
from ..config import validate
from ..resolver import DiscoveryMiss
from ..diagnostics import emit
from ..perforce import MappingError

from .integrity import decode, digest


class RuleOutcome(Exception):
    def __init__(self, status, message):
        """Carry an expected step outcome and its explanation back to the rule loop."""
        self.status, self.message = status, message
        super().__init__(message)


class PlanState:
    """Own the original snapshots and the accumulated changes for one plan."""

    def __init__(self, p4, config, catalog=None):
        """Load the rule pack and inputs, then create the working state for this run."""
        self.p4 = p4
        self.run_id = uuid.uuid4().hex[:8]
        self.catalog = (
            validate_spec(catalog) if catalog is not None else load_spec(config=config)
        )
        self.config = validate(config, self.catalog)
        self.input_config = json.loads(json.dumps(self.config))
        self.snapshots, self.edits = {}, {}
        self.results, self.previews, self.rule_paths = [], [], []
        self.evidence = {}
        self.values = Values(
            self.catalog, self.config, read=self.optional_file, log=self.log
        )

    def log(self, message):
        """Attach the run ID so progress messages from one plan can be followed together."""
        emit(self.p4, f"[run {self.run_id}] {message}")

    def presence_report(self, rule, path, *, review_notes=None):
        """Build a callback that records what was found when scanning a whole current file."""

        def report(notice):
            """Record the scan notice and forward review findings to the current check."""
            self.log(
                f"{rule['id']}: file-wide presence check: {path}: {notice['message']}"
            )
            if notice["review"]:
                if review_notes is not None:
                    review_notes.append(notice["message"])
                else:
                    self.result(rule, "review", notice["message"], [path])

        return report

    def preview(self, rule, target_path, content, *, reference_path=None, note=""):
        """Record inspection-only content; it is never passed to the executor."""
        raw_content = content if isinstance(content, bytes) else content.encode("utf-8")
        reference_snapshot = self.snapshots.get(reference_path, {})
        file_type = (
            reference_snapshot.get("type", "text")
            if isinstance(content, bytes)
            else "text"
        )
        if isinstance(content, bytes):
            try:
                content, _ = decode(content)
            except UnicodeDecodeError:
                content = (
                    f"<binary content: {len(content)} bytes; SHA-256 {digest(content)}>"
                )
        self.previews.append(
            {
                "rule": rule["id"],
                "title": rule["title"],
                "source": rule["source"],
                "target_path": target_path,
                "reference_path": reference_path,
                "note": note,
                "content": content,
                "content_base64": base64.b64encode(raw_content).decode("ascii"),
                "file_type": file_type,
            }
        )

    def result(self, rule, status, message, paths=None):
        """Record one check, its status, the reason, and the depot paths behind it."""
        self.log(f"[{status.upper()}] {rule['id']}: {message}")
        for path in paths or []:
            self.log(f"{rule['id']} evidence path: {path}")
        self.results.append(
            {
                "rule": rule["id"],
                "title": rule["title"],
                "source": rule["source"],
                "status": status,
                "message": message,
                "paths": paths or [],
                "evidence": [
                    self.evidence[p] for p in paths or [] if p in self.evidence
                ],
            }
        )

    def snapshot(self, path, *, optional=False):
        """Read and cache one exact depot revision. An absent optional file gets an empty snapshot."""
        # The first read fixes the original revision for this run. Later reads reuse those exact bytes.
        if path in self.snapshots:
            self.log(
                f"Content cache reused: {path}#{self.snapshots[path]['revision']}; no new p4 print needed."
            )
            return self.snapshots[path]
        files = self.p4.files(path)
        if not files:
            if not optional:
                raise ValueError(f"Required file is absent: {path}")
            snapshot = {
                "path": path,
                "revision": None,
                "type": "text",
                "sha256": None,
                "content": "",
            }
        else:
            if len(files) != 1:
                raise ValueError(f"Expected a single file: {path}")
            rev = int(files[0]["rev"])
            content = self.p4.read_file(path, rev)
            snapshot = {
                "path": path,
                "revision": rev,
                "type": files[0].get("type", "text"),
                "sha256": digest(content),
                "content": base64.b64encode(content).decode("ascii"),
            }
        self.log(
            f"Snapshot recorded: {path}#{snapshot['revision']}; type={snapshot['type']}; SHA-256={snapshot['sha256']}"
        )
        self.snapshots[path] = snapshot
        return snapshot

    def content(self, path):
        """Read proposed bytes if a previous rule edited this file, otherwise use the original bytes."""
        if path in self.edits:
            return base64.b64decode(self.edits[path]["after"])
        return base64.b64decode(self.snapshot(path)["content"])

    def propose(self, path, content, rule, *, file_type=None):
        """Compare proposed bytes with the original revision and keep one accumulated edit per file."""
        before = self.snapshot(path, optional=True)
        original = base64.b64decode(before["content"])
        # A later rule may undo an earlier edit. Drop the proposal if the file is back to its original contents.
        if content == original and before["revision"] is not None:
            self.edits.pop(path, None)
            self.log(
                f"{rule['id']}: no content changes needed: {path}#{before['revision']}"
            )
            return False
        if path not in self.edits:
            self.log(
                f"{rule['id']}: resolving local edit destination in workspace {self.config['perforce']['client']}: {path}"
            )
            local = self.p4.where(path)
            self.edits[path] = {
                "path": path,
                "local_path": local,
                "revision": before["revision"],
                "before_sha256": before["sha256"],
                "before": before["content"],
                "type": file_type or before["type"],
                "rules": [],
                "sources": [],
            }
        edit = self.edits[path]
        edit["after"] = base64.b64encode(content).decode("ascii")
        edit["after_sha256"] = digest(content)
        if rule["id"] not in edit["rules"]:
            edit["rules"].append(rule["id"])
            edit["sources"].append(rule["source"])
        try:
            old, _ = decode(original)
            new, _ = decode(content)
            edit["diff"] = "".join(
                difflib.unified_diff(
                    old.splitlines(True),
                    new.splitlines(True),
                    fromfile=path
                    + (f"#{before['revision']}" if before["revision"] else " (absent)"),
                    tofile=path + " (proposed)",
                )
            )
        except UnicodeDecodeError:
            edit["diff"] = (
                f"Binary copy: {len(original)} -> {len(content)} bytes; SHA-256 {digest(content)}"
            )
        self.log(
            f"{rule['id']}: proposed edit recorded for {path}; {len(original)} -> {len(content)} bytes; SHA-256 {digest(content)}"
        )
        return True

    def optional_file(self, file_id):
        """Let a derived value read text from a file that may be absent."""
        try:
            path = self.resolver.locate(file_id, optional=True)
        except DiscoveryMiss:
            return None
        return decode(self.content(path))[0] if path else None

    def _file(self, file_id, *, optional=False, absent=False):
        """Resolve a rule file ID and remember the paths and roles used as evidence."""
        # Include targets created earlier in this plan even though Perforce cannot list them yet.
        virtual = (
            set(self.edits).intersection(self.resolver.candidates(file_id))
            if self.edits and self.catalog["files"][file_id]["kind"] == "file"
            else set()
        )
        if virtual:
            live = self.resolver.locate(file_id, optional=True)
            choices = virtual | ({live} if live else set())
            if len(choices) != 1:
                raise MappingError("Multiple live/proposed files match " + file_id)
            path = choices.pop()
        else:
            path = self.resolver.locate(file_id, optional=optional, allow_absent=absent)
        paths = (
            [r["depotFile"] for r in path]
            if isinstance(path, list)
            else ([path] if path else [])
        )
        source_id = self.catalog["files"][file_id]["source"]
        role = self.catalog["sources"][source_id].get("role", "current")
        for name in paths:
            self.rule_paths.append(name)
            self.evidence[name] = {
                "path": name,
                "file": file_id,
                "source": source_id,
                "role": role,
            }
        return path

    def _message(self, value):
        """Fill in a rule message using the identifiers resolved for this run."""
        return (
            str(self.values.eval(value))
            if isinstance(value, dict)
            else self.values.template(value)
        )

    def _missing(self, step, key, message, default="review"):
        """Stop this step with the status its JSON policy assigns to missing information."""
        policy = step.get("policy", {}).get(key, default)
        raise RuleOutcome(
            {"skip": "skipped", "block": "blocked"}.get(policy, policy), message
        )

    def record_preview(
        self,
        rule,
        file_id,
        path,
        *,
        preview="",
        reference=None,
        desired="present",
    ):
        """Attach file format and intent to a preview. Combine compatible snippets for the same rule and target."""
        file = self.catalog["files"][file_id]
        self.preview(
            rule,
            path,
            preview,
            reference_path=reference,
            note=(
                "Required absence: remove selected content if present."
                if desired == "absent"
                else "Content selected by the JSON rule; the reference supplies selected values."
            ),
        )
        self.previews[-1].update(
            format=file["format"],
            desired=desired,
        )
        latest = self.previews[-1]
        # Join compatible snippets for one rule and target. XML and binary previews keep their own boundaries.
        earlier = next(
            (
                p
                for p in self.previews[:-1]
                if p["rule"] == rule["id"]
                and p["target_path"] == path
                and p.get("desired") == desired == "present"
                and p.get("format") not in ("xml", "binary")
            ),
            None,
        )
        if earlier is not None:
            content = earlier["content"].rstrip("\n") + "\n" + latest["content"]
            earlier.update(
                content=content,
                content_base64=base64.b64encode(content.encode("utf-8")).decode(
                    "ascii"
                ),
            )
            self.previews.pop()

    def _write(self, path, text, rule, encoding="utf-8", *, file_type=None):
        """Encode the proposed text and stage its bytes in memory for review."""
        return self.propose(
            path,
            text.encode(encoding) if isinstance(text, str) else text,
            rule,
            file_type=file_type,
        )

    def _text(self, path, *, create=False):
        """Read the latest proposed or original text and the encoding to use when staging edits."""
        before = self.snapshot(path, optional=create)
        raw = base64.b64decode(
            self.edits.get(path, before).get("after", before["content"])
        )
        return decode(raw)

    def parameters(self, value):
        """Expand placeholders in strings, including strings nested in lists and dictionaries."""
        if isinstance(value, str):
            return self.values.template(value)
        if isinstance(value, list):
            return [self.parameters(v) for v in value]
        if isinstance(value, dict):
            return {k: self.parameters(v) for k, v in value.items()}
        return value
