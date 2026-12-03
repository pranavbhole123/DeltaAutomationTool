# Plan and apply workflow

[Qualcomm WCN illustrated low-level design](qcom-wcn-lld/README.md) follows a real package rule from JSON to a pending changelist.

![GUI plan and apply workflow](architecture.svg)

| Module under `bt_delta/` | Responsibility |
| --- | --- |
| `gui.py`, `config.py` | Collect and validate inputs. The GUI calls the planner and receives the generated plan. |
| `rules/spec.py`, `rules/schema.py` | Load and validate the selected JSON specification. |
| `rules/expressions.py` | Evaluate derived identifiers and conditions. |
| `planner/`, `resolver.py` | Run applicable rules, locate mapped depot files, record proposed changes and save reports. |
| `content/` | Implement rule operations and read or edit Make, init, XML, JSON and other supported content. |
| `selection.py` | Build the subset of proposed edits chosen during review. |
| `executor.py` | Verify the approved plan and workspace, then apply selected edits to a pending changelist. |
| `perforce.py` | Run Perforce commands and interpret server results. |
| `diagnostics.py` | Record diagnostics for the run. |

The [editable diagram](architecture.mmd) follows the normal GUI workflow. Tests supply an in-memory Perforce implementation for repeatable planning and apply scenarios.

## Reading the planner

Start with [engine.py](../bt_delta/planner/engine.py). Its `build()` method runs the rules and returns the plan to the GUI. Follow one step into [steps.py](../bt_delta/planner/steps.py) to see how a JSON operation becomes a check or a proposed edit.

- [state.py](../bt_delta/planner/state.py) keeps the original depot bytes, accumulated edits, previews and evidence for one run.
- [sync_block.py](../bt_delta/planner/sync_block.py) handles a reference block such as an HCF product filter.
- [merge_tree.py](../bt_delta/planner/merge_tree.py) pairs a tree of reference JSON files with its current destinations.
- [executor.py](../bt_delta/executor.py) compares the selected plan with the approved copy and rechecks depot revisions, file bytes and workspace mappings before opening files.
- [reports.py](../bt_delta/planner/reports.py) formats review text and saves the reports, including the Excel summary.
