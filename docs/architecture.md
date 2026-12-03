# Plan and apply workflow

![GUI plan and apply workflow](architecture.svg)

| Module under `bt_delta/` | Responsibility |
| --- | --- |
| `gui.py`, `config.py` | Collect and validate inputs. The GUI calls the planner and receives the generated plan. |
| `rules/spec.py`, `rules/schema.py` | Load and validate the selected JSON specification. |
| `rules/expressions.py` | Evaluate derived identifiers and conditions. |
| `planner.py`, `resolver.py` | Run applicable rules, locate mapped depot files, record proposed changes and save reports. |
| `content/` | Implement rule operations and read or edit Make, init, XML, JSON and other supported content. |
| `selection.py` | Build the subset of proposed edits chosen during review. |
| `executor.py` | Verify the approved plan and workspace, then apply selected edits to a pending changelist. |
| `perforce.py` | Run Perforce commands and interpret server results. |
| `diagnostics.py` | Record diagnostics for the run. |

The [editable diagram](architecture.mmd) follows the normal GUI workflow. Tests supply an in-memory Perforce implementation for repeatable planning and apply scenarios.
