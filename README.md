# Cedar & Pine payroll reconciliation

Reconciles time-clock hours against the payroll register for one pay period, classifies every discrepancy, and builds the GL journal entry with held-out amounts. Built for the Gusto Sales Engineer take-home. All data is fictional.

## Run it

```
pip install -r requirements.txt
python recon.py --period 2026-10-05    # YYYY-MM-DD = pay period start date (the folder name under data/)
python -m pytest                       # 50 tests
```

## Next pay period

1. Create a folder named for the pay period's start date: `data/2026-10-19/`.
2. Put the three exports in it, named `time_clock.csv`, `payroll_register.csv`, `gl_mapping.csv`.
3. Run `python recon.py --period 2026-10-19`. Results go to `output/2026-10-19/`.

No config edits are needed for a normal run. Each period's inputs and results stay in their own folders; re-running a period overwrites that period's results (the report shows when it was generated). New states, locations, GL accounts, OT thresholds or OT multipliers are config changes, not code changes. Each state is one entry in `config.json`, so a state can't be half-added.

## What it does

`load → validate → normalize → dedupe → full outer join → recalculate → classify → journal entry`

- **Load:** every column read as text so nothing is coerced silently; headers normalized to snake_case. A missing or empty file stops the run with a clear message.
- **Validate (schema-driven, from config):** required columns (missing = hard stop), extra columns (reported), types, states and locations from the `states` block, blank IDs, non-finite numbers (NaN, Infinity), rates above zero, no negative hours, weeks outside the pay period, impossible hours, payroll status format. Bad rows are excluded and reported, never silently fixed. A missing or inconsistent config setting stops the run with a one-line message.
- **Normalize:** IDs uppercased (each change is reported as a data issue); payroll `status` split into status + termination date.
- **Dedupe:** identical time-clock rows for the same employee-week are counted once and reported; conflicting rows, and employees listed twice in payroll, are held for a decision.
- **Join:** full outer join on employee ID, so payroll-only and time-clock-only employees are caught. Time-clock location is cross-checked against payroll state. A GL mapping that lists two accounts for the same location and department is held, not guessed.
- **Recalculate:** regular/OT per week using that state's rules (weekly threshold, daily threshold if any, OT multiplier), pay in `Decimal`, rounded half-up per employee.
- **Classify:** each issue gets a type (data / configuration / product or integration gap / decision needed), reasoning and what to check. Missed weekly OT (setup issue) and missed daily OT (sync gap) are reported separately, each with its own dollar amount, and overpaid OT has its own wording.
- **Journal entry:** debits by wage expense account, credit Wages Payable; anything unsupported is held out with a reason. The script asserts debits = credits.

## Outputs (`output/<period>/`)

| File | Contents |
|---|---|
| `report.md` | Human-readable summary of everything below, with pay period and generation time |
| `employees.csv` | Every employee: expected vs payroll hours and pay, matches / flagged |
| `issues.csv` | One row per discrepancy with classification, $ effect, reasoning and check |
| `journal_entry.csv` | Proposed entry |
| `held.csv` | Amounts held out and why |
| `findings.csv` | Every normalization and validation event |

## Config (`config.json`)

| Setting | Meaning |
|---|---|
| `data_dir`, `output_dir` | Parent folders; each period gets a subfolder named by its start date |
| `pay_period_days` | Length of the pay period (14); end date = start + 13 days |
| `file_names` | Expected file names inside each period folder |
| `schemas` | Required columns and types per file (`id`, `text`, `date`, `decimal` ≥ 0, `positive` > 0, `state`, `location`) |
| `states` | One entry per state: its locations, weekly OT threshold, daily OT threshold (`null` = none) and OT multiplier. Allowed states and locations are built from this |
| `limits` | Hours that are physically impossible |
| `rounding` | Decimal rounding mode (half-up; Python's default half-even gets cents wrong) |
| `wages_payable_account` | Credit side of the entry |

## Assumptions

- When daily and weekly OT both apply in a week, OT = max(daily OT, weekly OT), so no hour counts twice. This matches Colorado's rule that whichever calculation pays more applies (COMPS Order Rule 4.1.2).
- When an employee is short both weekly and daily OT, payroll's OT hours are credited to the weekly rule first; the rest is reported as daily OT.
- Daily OT uses `max_daily_hours`, which shows only the longest day. Two 12+ hr days in one week would be undercounted. Colorado's third trigger (any 12 consecutive hours) can't be seen in this data at all.
- A payroll-only employee in a state with more than one location can't be assigned a GL location, so they are held.
- The journal entry posts corrected pay, which assumes underpayments are paid by rerun or off-cycle.

`docs/expected_results.md` has the hand-worked numbers the tests assert. `docs/script_overview.md` explains how the script is laid out.
