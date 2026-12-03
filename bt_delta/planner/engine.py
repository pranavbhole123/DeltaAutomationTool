"""Start a planning run and coordinate rules until the plan is ready for review."""

import json
from datetime import datetime, timezone
from ..rules.spec import rule_source, get_value
from ..rules.expressions import Unresolved
from ..resolver import DiscoveryMiss, Resolver
from ..perforce import PerforceTimeout

from .integrity import canonical, digest, seal
from .state import RuleOutcome
from .steps import StepRunner


class Planner(StepRunner):
    """Run a rule pack against the selected reference and current templates."""

    def context(self):
        """Load template mappings, resolve derived values and check pack-wide requirements."""
        for key, source in self.catalog["sources"].items():
            if source.get("input"):
                self.log(
                    f"Inputs: {key} template={get_value(self.config, source['input'])}"
                )
        self.resolver = Resolver(self.p4, self.config, self.catalog, values=self.values)
        for name, item in self.catalog["derive"].items():
            try:
                value = self.values.variable(name)
                if value is not None:
                    self.log(f"Resolved {name}={value}")
            except (Unresolved, ValueError) as exc:
                self.log(f"Derivation {name} unresolved: {exc}")
                if item.get("required"):
                    raise
        for item in self.catalog.get("preconditions", []):
            if not self.values.condition(item["condition"]):
                raise ValueError(self._message(item["message"]))

    def build(self):
        """Run eligible rules in dependency order and return a sealed plan for review."""
        self.log(
            f"START normal plan: rules={self.catalog['id']}; workspace={self.config['perforce']['client']}"
        )
        plan = {
            "schema_version": 1,
            "mode": "live",
            "run_id": self.run_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "catalog_sha256": digest(canonical(self.catalog)),
            "source": self.catalog.get("source", self.catalog["title"]),
            "rules_id": self.catalog["id"],
            "rules_schema_version": 2,
            "input_config": self.input_config,
            "title": self.catalog.get("report", {}).get("title", self.catalog["title"]),
            "connection": self.config["perforce"],
            "identity": self.p4.identity(),
            "workspace": self.p4.workspace_spec(),
        }
        completed = {}
        try:
            self.context()
        except Exception as exc:
            self.result(
                {"id": "setup", "title": "Resolve project inputs", "source": "Inputs"},
                "blocked",
                str(exc),
            )
        else:
            # Pick the first rule whose prerequisites have finished. This preserves pack order when several are ready.
            pending = list(self.catalog["rules"])
            while pending:
                ready = next(
                    (
                        r
                        for r in pending
                        if all(d in completed for d in r.get("depends_on", []))
                    ),
                    None,
                )
                if ready is None:
                    raise ValueError("Unresolved rule dependencies")
                pending.remove(ready)
                rule = dict(ready, source=rule_source(ready))
                self.rule_paths = []
                # Remember the accumulated edits before starting this rule so a later step can fail safely.
                previous = json.loads(json.dumps(self.edits))
                npreviews, nresults = (
                    len(self.previews),
                    len(self.results),
                )
                self.log(f"RULE START {rule['id']}: {rule['title']}")
                try:
                    if any(
                        completed[d] not in ("pass", "change")
                        for d in rule.get("depends_on", [])
                    ):
                        raise RuleOutcome(
                            "review",
                            "A prerequisite rule is unresolved; no edits proposed.",
                        )
                    if not self.values.condition(rule.get("when", True)):
                        raise RuleOutcome(
                            "skipped",
                            rule.get("disabled_message", "Rule condition is disabled."),
                        )
                    statuses, messages = [], []
                    for step in rule["steps"]:
                        if not self.values.condition(step.get("when", True)):
                            continue
                        try:
                            status, message = self.execute_step(rule, step)
                        except RuleOutcome as exc:
                            if exc.status != "skipped":
                                raise
                            status, message = exc.status, exc.message
                        if step["op"] != "assert" or len(rule["steps"]) == 1:
                            statuses.append(status)
                        messages.append(message)
                    # One rule can have several step outcomes. The first status in this priority list wins.
                    status = next(
                        (
                            s
                            for s in (
                                "blocked",
                                "review",
                                "change",
                                "pass",
                                "manual",
                                "skipped",
                            )
                            if s in statuses
                        ),
                        "skipped",
                    )
                    self.result(
                        rule,
                        status,
                        "\n".join(dict.fromkeys(messages)) or "No applicable steps.",
                        list(dict.fromkeys(self.rule_paths)),
                    )
                except Exception as exc:
                    # Discard only this rule’s partial work. Completed rules keep their results and edits.
                    self.edits = previous
                    del self.previews[npreviews:]
                    del self.results[nresults:]
                    if isinstance(exc, RuleOutcome):
                        status, message = exc.status, exc.message
                    elif isinstance(exc, (Unresolved, DiscoveryMiss)):
                        status, message = "review", str(exc)
                    else:
                        status, message = "blocked", str(exc)
                    self.result(
                        rule,
                        status,
                        message,
                        list(
                            dict.fromkeys(
                                self.rule_paths
                                + (exc.paths if isinstance(exc, DiscoveryMiss) else [])
                            )
                        ),
                    )
                    if isinstance(exc, PerforceTimeout):
                        self.result(
                            {
                                "id": "planning.stopped",
                                "title": "Planning stopped",
                                "source": "Perforce",
                            },
                            "blocked",
                            "Remaining rules were not run after a timeout.",
                        )
                        break
                completed[rule["id"]] = status
        try:
            description = self.values.template(
                self.catalog.get("report", {}).get("changelist", self.catalog["title"])
            )
        except Unresolved:
            description = self.catalog["title"]
        # Collect the run into ordinary data so the GUI can review it and the executor can verify it later.
        plan.update(
            config=self.config,
            templates=(
                getattr(self, "resolver", None).specs
                if hasattr(self, "resolver")
                else {}
            ),
            source_roles={
                k: v.get("role", "current") for k, v in self.catalog["sources"].items()
            },
            source_roots=(
                getattr(self, "resolver", None).roots
                if hasattr(self, "resolver")
                else {}
            ),
            checks=self.results,
            snapshots=list(self.snapshots.values()),
            changes=list(self.edits.values()),
            previews=self.previews,
            changelist_description=description,
            variables=self.values.cache,
        )
        plan = seal(plan)
        self.log(
            f"END normal plan: {len(self.results)} checks; {len(plan['changes'])} file(s)."
        )
        return plan
