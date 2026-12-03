# Qualcomm WCN low-level design

**Generate plan** reads the reference and current files and proposes edits. **Apply** takes the edits the reviewer selected, rechecks the files and opens them in a pending Perforce changelist. This walkthrough follows the WCN pack at commit `aa53550` on `final_chance`. The filenames, rule IDs and function names come from that revision. The B20 example uses a small illustrative current file.

[Open the nine-page illustrated guide (PDF)](../../output/pdf/qualcomm-wcn-low-level-design.pdf)

## Read the diagrams in order

| Image | Question it answers | Where to look in the code |
| --- | --- | --- |
| [1 · Major files and functions](wcn-1.png) | Which file owns each part of the workflow? | [main.py](../../main.py), [gui.py](../../bt_delta/gui.py), [planner/engine.py](../../bt_delta/planner/engine.py) |
| [2 · Button-to-Perforce sequence](wcn-2.png) | Who receives the plan, and how does the GUI stay responsive? | [App.run, poll, show_plan and apply](../../bt_delta/gui.py) |
| [3 · Inside the rule pack](wcn-3.png) | What do inputs, sources, derive, files, steps and policy each contribute? | [qcom-wcn.json](../../checklist/qcom-wcn.json), [expressions.py](../../bt_delta/rules/expressions.py) |
| [4 · File discovery](wcn-4.png) | How does a logical file ID become a real depot path? | [Resolver.candidates, inventory and locate](../../bt_delta/resolver.py), [View translation and P4CLI](../../bt_delta/perforce.py) |
| [5 · B20 worked example](wcn-5.png) | Why do some packages get added while an existing package stays where it is? | [make_content.py](../../bt_delta/content/make_content.py), [operations.py](../../bt_delta/content/operations.py) |
| [6 · Planner state](wcn-6.png) | What does the next rule see when two rules touch the same file? | [Planner.run_rule and run_steps](../../bt_delta/planner/engine.py), [PlanState](../../bt_delta/planner/state.py) |
| [7 · Init and HAL decisions](wcn-7.png) | What happens to a command in a different event or a HAL with a different format? | [reference.py](../../bt_delta/content/reference.py), [transforms.py](../../bt_delta/content/transforms.py), [xml_ops.py](../../bt_delta/content/xml_ops.py) |
| [8 · All 17 WCN rules](wcn-8.png) | Which worksheet rows use which of the nine operations? | [WCN pack](../../checklist/qcom-wcn.json), [HANDLERS](../../bt_delta/planner/steps.py) |
| [9 · Review and Apply](wcn-9.png) | Who writes the files, and what remains if applying fails partway? | [selection.py](../../bt_delta/selection.py), [executor.py](../../bt_delta/executor.py) |

## Walk B20 in the debugger

1. Start at `App.generate()`. It collects the form inputs and calls `App.run()` to start a worker. The worker calls `generate_reports()`, which constructs `P4CLI` and runs `Planner.build()`. When the worker returns, the GUI’s `poll()` calls `show_plan()`. [GUI](../../bt_delta/gui.py)
2. In the WCN JSON, find the rule ID `vendor.packages`. Its worksheet address is `QCOM-WCN!B20`. Its step names the operation `make.content`, the reference file ID, the current file ID, and the selectors. The workbook address labels the report. The JSON supplies the behavior. [WCN pack](../../checklist/qcom-wcn.json)
3. In `run_steps()`, follow `execute_step(planner, rule, step)`. It expands step parameters and looks up `HANDLERS[step["op"]]`. For B20 the registered function is `apply_actions_step()`. [engine.py](../../bt_delta/planner/engine.py) · [steps.py](../../bt_delta/planner/steps.py)
4. Inside that function, `read_reference()` and `read_target()` resolve the two file IDs. On the first content read, `snapshot()` records the depot revision and file bytes. A target edited by an earlier rule supplies its latest proposed text. [resolver.py](../../bt_delta/resolver.py) · [state.py](../../bt_delta/planner/state.py)
5. `select_actions()` calls `select_content()` for B20. The JSON’s `select` object describes which statements to take **from the reference**. A recognized Bluetooth heading can include a package such as `msnv12.bin` even when its name does not match the package regex. After a blank line or a different heading ends that section, the configured package and include selectors can still match individual statements. [operations.py](../../bt_delta/content/operations.py) · [make_content.py](../../bt_delta/content/make_content.py)
6. `apply_actions()` first runs against empty text for the preview, then against the current target. For a `make_content` action it calls `apply_content()`. The editor searches for each member of `PRODUCT_PACKAGES` and each selected include. `_write()` hands the proposed bytes to `propose()`. This is still the planning stage. [steps.py](../../bt_delta/planner/steps.py) · [state.py](../../bt_delta/planner/state.py)

With one existing firmware package and an unrelated audio setting, the example produces this diff. The first two lines are context. The four lines beginning with `+` are the additions.

```diff
 PRODUCT_PACKAGES += msbtfw12.tlv
 AUDIO_FEATURE := false
+#Bluetooth
+include device/samsung/xcover7pro_common/Bluetooth/Bluetooth.mk
+PRODUCT_PACKAGES += msbtfw12.mbn msnv12.bin btcoex_cont_config
+include vendor/samsung/hardware/vendor/bluetooth/bluetooth_device.mk
```

The reviewer’s checkboxes act later. `ReviewSelection.plan_for()` reconstructs the chosen after-bytes from the original before-bytes and the checked edits. `capture_approval()` takes a copy of that selection. `execute()` receives the selected plan and the approved copy. [selection.py](../../bt_delta/selection.py) · [gui.py](../../bt_delta/gui.py) · [executor.py](../../bt_delta/executor.py)

## Where to look when a result surprises you

| Symptom or question | First place to inspect |
| --- | --- |
| The pack fails to load | `load_spec()` and `validate_spec()` check the pack. `validate_document()` checks JSON structure. `validate_step()` checks operation-specific combinations such as source, target and file format. [spec.py](../../bt_delta/rules/spec.py) · [schema.py](../../bt_delta/rules/schema.py) · [step_validation.py](../../bt_delta/rules/step_validation.py) |
| The wrong model, AP or firmware filename appears | Check WCN’s `derive` and `lookups`. The current model prefers the log’s `TARGET`. The AP prefers the log’s board value. The firmware lookup uses the WLAN chip read from the reference vendor board. [WCN pack](../../checklist/qcom-wcn.json) · [expressions.py](../../bt_delta/rules/expressions.py) |
| A command already exists in another init event | `_init_commands()` checks commands across current actions. If the matching target exists only in another event, it keeps that command and reports the timing difference for review. It uses `_select_init_stanza()` when a missing command needs placement among repeated events. [transforms.py](../../bt_delta/content/transforms.py) |
| A manifest entry exists but B34:C34 reports REVIEW | Check the identity pair of HAL name and format, then inspect transport, version, interface/instance pairs and fqnames. WCN requests review for differences in an existing match. [WCN pack](../../checklist/qcom-wcn.json) · [xml_ops.py](../../bt_delta/content/xml_ops.py) |
| Optional CSC processing found regional JSON files | `merge_tree()` pairs reference/current paths and handles the inventory. `merge_missing()` adds missing keys while preserving existing values. [merge_tree.py](../../bt_delta/planner/merge_tree.py) · [json_ops.py](../../bt_delta/content/json_ops.py) |
| An Excel row says Fail | The spreadsheet displays an internal BLOCKED result as Fail. For the full reason and evidence paths, open the same run’s `plan.txt`. For discovery attempts, inspect `runtime.log`. [excel_report.py](../../bt_delta/excel_report.py) · [reports.py](../../bt_delta/planner/reports.py) · [diagnostics.py](../../bt_delta/diagnostics.py) |
| Apply reports a stale or locally modified file | `check_snapshot()` rechecks the depot revision and bytes. `check_local()` checks the local mapping, open state and local contents before the executor creates a changelist. [executor.py](../../bt_delta/executor.py) |
