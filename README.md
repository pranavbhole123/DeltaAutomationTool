# Delta Automation

Delta Automation prepares Perforce edits from a reference template and a current template. Each JSON rule pack defines which files to read, what to check, and what to copy.

## Run the desktop app

Install the Excel reporting dependency with `python -m pip install -r requirements.txt` (Windows: `py -3 -m pip install -r requirements.txt`). Start `python main.py` or open `start.bat` on Windows. The app requires Python with Tk and a working Perforce client.
Keep the terminal open to see live progress. The same messages are saved in `runtime.log`.

1. Select the SLSI, QCOM-WCN, QCOM-QCA, or a custom rules file.
2. Enter the model, template names and Perforce connection details. Optionally browse for a current build log to resolve device identifiers. SLSI reads `ro.product.board`, `TARGET` and `MODEL`. The Qualcomm packs read `TARGET` and `target_board` or `TARGET_BOARD_PLATFORM`. Blank, conflicting or unavailable values fall back to the pack’s normal inference. Enable JDM when applicable. Enable CSC and enter the current and reference CSC paths to include carrier features.
3. Select **Generate plan**. Review the file statuses and proposed edits. The three-column Excel summary (`summary.xlsx`), detailed reasons, diffs and empty-file previews are saved under `reports/`.
4. Use the file and edit checkboxes to choose changes. Approve the selection and apply it to create a pending changelist in your workspace. Submit it separately through Perforce.

## Maintenance

See the [architecture](docs/architecture.md), [rule guide](docs/rules-explained.md), [schema reference](docs/rules.md) and [worksheet coverage](CHECKLIST_COVERAGE.md). Run the suite with `python -m unittest discover -s tests`. GUI tests require Tk and a display.
