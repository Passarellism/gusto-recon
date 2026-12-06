# recon.py: how it works

## Commands (run from inside the `gusto-recon` folder)

| Command | What it does |
|---|---|
| `pip install -r requirements.txt` | Install dependencies (first time only) |
| `python recon.py --period 2026-10-05` | Run the reconciliation for that pay period; reads `data/2026-10-05/`, writes `output/2026-10-05/`, prints the report |
| `python -m pytest` | Run the tests (add `-v` to list each test) |

On a Mac, use `python3` / `pip3` if `python` isn't found.

## New batch of CSVs

1. Make a folder under `data/` named for the pay period's start date (e.g. `data/2026-10-19/`).
2. Put the three files in it: `time_clock.csv`, `payroll_register.csv`, `gl_mapping.csv`.
3. Run `python recon.py --period 2026-10-19`. Results land in `output/2026-10-19/`.

No config edits needed. Folders are named by pay period, not run date, so re-running a period overwrites its results; `report.md` shows when it was generated.

## File layout (top to bottom = definitions only; nothing runs until the last block)

| Part | Purpose |
|---|---|
| Docstring | What the script does, how to run it, pipeline, "nothing fixed silently" rule |
| Imports | Built-in tools (argparse, decimal, json, re, sys, dates, paths) + pandas |
| Constants | `ZERO`, `CENT` for money; the four classification labels |
| `ISSUES` | Catalog: issue type → (classification, reasoning template, what to check) |
| `HOLD` | Issue types that hold an employee's whole amount out of the journal entry |
| `to_hours` | Formats hours for display (`40`, not `4E+1`). Not normalization |
| `finding` | Records one finding (source, employee, check, detail) |
| `load_csv` | Reads a CSV as text; clear error if missing or empty; normalizes headers to snake_case; trims whitespace |
| `validate` | Schema checks from config: required columns, extra columns, types, negatives, zero rates, allowed values; uppercases IDs; excludes bad rows with a finding |
| `check_time_clock` | Weeks inside the pay period, impossible hours, duplicate vs. conflicting rows |
| `parse_status` | Splits payroll `status` into status + termination date; only "Active" or "Terminated YYYY-MM-DD" accepted |
| `split_week` | OT rules for one week: weekly over 40, daily over 12 where the state has a daily rule, OT replaces regular |
| `reconcile` | Main logic (see run order) |
| `write_outputs` | Writes the CSVs and `report.md` to `output/<period>/` |
| `main` | Reads `--period`, loads config, runs `reconcile` and `write_outputs`; turns errors into a one-line message |

## How the data flows

No JSON conversion happens. The only JSON file is `config.json`, which holds the rules. The CSVs go like this:

1. `pd.read_csv` reads each CSV into a pandas table, with every value as text.
2. `validate` turns each row into a Python dictionary (e.g. `{"emp_id": "E1001", "total_hours": Decimal("38"), ...}`), converting the types as it goes.
3. The rest of the script works on those rows.

## Run order

1. **`main`**: read `--period`, load `config.json`, work out the period's data folder.
2. **`reconcile`** starts:
   1. Period end = start + `pay_period_days` − 1.
   2. For each file (time clock, payroll, GL map): `load_csv` → `validate`.
   3. Time clock: `check_time_clock` (period, impossible hours, duplicates/conflicts).
   4. Payroll: `parse_status` (termination dates); flag employees listed more than once.
   5. Build the GL lookup: (location, dept) → account.
   6. **Full outer join** time clock ↔ payroll on employee ID (catches payroll-only and clock-only employees).
   7. **For each employee:**
      - `split_week` per week → expected reg/OT; separate weeks after the termination date.
      - Calculate expected pay and payroll pay (Decimal, rounded half-up per employee).
      - Detect issues (payroll-only, clock-only, location mismatch, post-termination, OT/hours mismatch, name, conflict, payroll duplicate, ID format, duplicate, unmapped dept).
      - Fill in the `ISSUES` wording for each.
      - Decide post vs. hold: hold everything that can't be supported; otherwise post pre-termination pay and hold the rest.
   8. **Journal entry:** debit each wage expense account, credit Wages Payable; assert debits = credits.
3. **`write_outputs`**: `employees.csv`, `issues.csv`, `journal_entry.csv`, `held.csv`, `findings.csv`, `report.md` in `output/<period>/`.

## Tests (`tests/test_recon.py`, 30 total)

Run with `python -m pytest` (add `-v` to list each by name). Tests that change data copy the real files to a temporary folder first, so `data/` is never modified.

**Correct employees (3)**
| # | Test | What it checks |
|---|---|---|
| 1 | `test_correct_employees_not_flagged[E1002]` | Jonas matches and has no issues |
| 2 | `test_correct_employees_not_flagged[E1004]` | Tom matches and has no issues |
| 3 | `test_tom_weekly_ot` | Tom: 75 reg / 1 OT, $1,224.00 (weekly OT calculated right) |

**Discrepancies in this period's data (7)**
| # | Test | What it checks |
|---|---|---|
| 4 | `test_maya_weekly_ot_is_per_week_not_per_period` | Maya: 78 / 4 (not 80 / 2); configuration issue; +$44.00 |
| 5 | `test_priya_co_daily_ot_in_40_hour_week` | Priya: 74.5 / 1.5 from the 13.5-hr day; product gap; +$16.13; wording uses her state, not hard-coded |
| 6 | `test_rounding_is_half_up_not_bankers` | Priya's $1,650.125 rounds to $1,650.13, not $1,650.12 |
| 7 | `test_keisha_lowercase_id_and_name_mismatch` | Keisha: exactly two $0 data issues (ID format, name) |
| 8 | `test_luis_duplicate_counted_once` | Luis: 73 hrs, not 109; only issue is the duplicate |
| 9 | `test_dana_post_termination_hours_held` | Dana: only issue is post-termination hours; decision needed; $297.00 held |
| 10 | `test_sam_payroll_only_and_unmapped_dept_held` | Sam: payroll-only + unmapped dept; −$1,440.00; $1,440.00 held |

**Journal entry (2)**
| # | Test | What it checks |
|---|---|---|
| 11 | `test_journal_entry` | Exact amounts per account (6110 3,498.13; 6120 1,293.00; 6210 2,684.00; 6220 798.00; 2100 credit 8,273.13); $1,737.00 held |
| 12 | `test_tie_out_to_register` | Register $9,653.00 + $44.00 + $16.13 + $297.00 = posted + held |

**OT rules (2)**
| # | Test | What it checks |
|---|---|---|
| 13 | `test_georgia_has_no_daily_ot` | A 13.5-hr day in GA produces no OT |
| 14 | `test_overlap_rule_counts_hours_once` | CO 44-hr week with a 13.5-hr day → 4 OT, not 5.5 (stated assumption) |

**Paths this period's data doesn't hit (4)**
| # | Test | What it checks |
|---|---|---|
| 15 | `test_clock_only_employee_held` | Employee in time clock but not payroll: decision needed, held (no amount, no rate); rest of the entry unchanged |
| 16 | `test_conflicting_rows_held` | Two different rows for the same week: conflict, held at payroll's figure |
| 17 | `test_payroll_duplicate_held` | Employee listed twice in payroll: data issue, held |
| 18 | `test_location_state_mismatch_held` | Time-clock location doesn't match payroll state: data issue, held |

**Validation (10)**
| # | Test | What it checks |
|---|---|---|
| 19 | `test_missing_file_clear_error` | Missing file → clear "file not found" message |
| 20 | `test_empty_file_clear_error` | Empty file → clear "file is empty" message |
| 21 | `test_missing_column_fails_loudly` | Missing required column → run stops, names the column |
| 22 | `test_extra_column_reported` | Unexpected column → finding recorded; results unchanged |
| 23 | `test_bad_rows_excluded_and_reported` | Unknown location, week outside the period, impossible hours, negative hours → each excluded with a finding |
| 24 | `test_zero_rate_rejected` | Pay rate of 0 → row excluded with a finding |
| 25 | `test_bad_status_rejected[Terminated]` | "Terminated" with no date is rejected |
| 26 | `test_bad_status_rejected[Active 2026-10-09]` | "Active" with a date is rejected |
| 27 | `test_bad_status_rejected[Inactive]` | Unknown status is rejected |
| 28 | `test_bad_status_rejected[Terminated 2026-13-40]` | Impossible date is rejected |

**Command line (2)**
| # | Test | What it checks |
|---|---|---|
| 29 | `test_cli_writes_period_folder` | `--period 2026-10-05` writes all 6 files to `output/2026-10-05/`; report shows period and generation time |
| 30 | `test_cli_missing_period_folder_exits_cleanly` | A period with no data folder exits with a one-line error, not a crash |

## Change log

| Date | Change | Why |
|---|---|---|
| 2026-12-06 | Initial build: 16 tests passing, all numbers match `expected_results.md` | |
| 2026-12-06 | `daily_ot` check text uses `{state}` instead of hard-coded "CO staff" | Avoid hard-coding a state in the wording |
| 2026-12-06 | Status pattern tightened: only `Active` or `Terminated YYYY-MM-DD` (real date); anything else excluded with a finding | Old pattern accepted "Terminated" with no date and "Active 2026-10-09" |
| 2026-12-06 | Clear one-line error for a missing or empty input file | Previously crashed with a raw `FileNotFoundError` / `EmptyDataError` |
| 2026-12-06 | Extra (unexpected) columns recorded as a finding | Previously ignored silently; broke the "nothing silent" rule |
| 2026-12-06 | Negative values reported as "is negative" | Old message ("not a valid decimal") was misleading |
| 2026-12-06 | One folder per pay period: `--period` chooses `data/<period>/` and `output/<period>/`; period end = start + 13 days | New batches need no config edits; each period's inputs and outputs kept separately |
| 2026-12-06 | Run date/time and pay period stamped in `report.md` | Shows when each period's results were generated |
| 2026-12-06 | Employee listed more than once in payroll: data issue, held | Previously the last row silently won |
| 2026-12-06 | Time-clock location cross-checked against payroll state: data issue, held | A mismatch changes the GL account and OT rules |
| 2026-12-06 | Pay rate must be above zero (new `positive` type in config) | A zero rate previously passed |
| 2026-12-06 | Tests added for clock-only employees, conflicting rows and every change above: 30 passing. Checked that new tests fail when their check is removed | Paths not hit by this period's data were untested |
| Considered, not done | Flag a termination date that falls inside a week (e.g. Dana: 10/09 inside the 10/05–10/11 week) | Kept as a note in the controller ask instead |
| Considered, not done | Move `ISSUES` wording to its own file | Script is ~340 lines; the 150–250 target was a guide, not a rule |