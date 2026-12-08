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

## Adding a state or location

Add one entry under `states` in `config.json` (locations, weekly OT hours, daily OT hours or `null`, OT multiplier), plus its GL rows in `gl_mapping.csv`. Allowed states and locations are built from that entry, so nothing else needs editing. A second location in an existing state is one more item in that state's `locations` list.

## File layout (top to bottom = definitions only; nothing runs until the last block)

| Part | Purpose |
|---|---|
| Docstring | What the script does, how to run it, pipeline, "nothing fixed silently" rule |
| Imports | Built-in tools (argparse, collections, decimal, json, re, sys, dates, paths) + pandas (CSV read/write only) |
| Constants | `ZERO`, `CENT` for money; the four classification labels; source labels; required config settings |
| `ISSUES` | Catalog: issue type → (classification, reasoning template, what to check) |
| `HOLD` | Issue types that hold an employee's whole amount out of the journal entry |
| `to_hours`, `finding`, `group_by_emp` | Small helpers: hours display, record a finding, group rows by employee in one pass |
| **Config** | |
| `check_config` | Required settings present; each state complete; no location under two states. Clear one-line error otherwise |
| `state_rules` | Each state's rules as `Decimal`, plus location → state, built from the one `states` block |
| `load_config` | Reads `config.json` and runs `check_config` |
| **Load and validate** | |
| `load_csv` | Reads a CSV as text; clear error if missing or empty; normalizes headers to snake_case; trims whitespace |
| `validate` | Schema checks: required/extra columns, types, blank IDs, non-finite numbers, negatives, zero rates, states/locations from config; uppercases IDs; excludes bad rows with a finding |
| `check_time_clock` | Weeks inside the pay period, impossible hours, duplicate vs. conflicting rows |
| `parse_status` | Splits payroll `status` into status + termination date; only "Active" or "Terminated YYYY-MM-DD" accepted |
| `build_gl` | (location, dept) → account; same-account duplicates noted, conflicting accounts held |
| `load_inputs` | Job 1: load and check the three files |
| `index_payroll` | Job 2: payroll by ID; duplicates flagged |
| **Rules and pay** | |
| `split_week` | One week under one state's rules: weekly and daily OT, OT = max of the two, OT replaces regular |
| `employee_place` | Work state and GL location for one employee |
| `compute_pay` | Job 4: expected hours and pay, split at the termination date; tracks weekly-rule OT separately |
| **Issues** | |
| `ot_issues` | Hours/OT mismatch: hours issue, overpaid OT, or missed OT split into weekly (setup) and daily (sync gap) |
| `detect_issues` | Job 5: every issue for one employee |
| **Posting** | |
| `post_or_hold` | Job 6a: post or hold one employee's pay |
| `build_entry` | Job 6b: debits by account, credit Wages Payable, check it balances |
| `reconcile` | Runs the jobs in order (see run order) |
| `write_outputs` | Writes the CSVs and `report.md` to `output/<period>/` |
| `main` | Reads `--period`, loads config, runs `reconcile` and `write_outputs`; turns errors into a one-line message |

## How the data flows

No JSON conversion happens. The only JSON file is `config.json`, which holds the rules. The CSVs go like this:

1. `pd.read_csv` reads each CSV into a pandas table, with every value as text.
2. `validate` turns each row into a Python dictionary (e.g. `{"emp_id": "E1001", "total_hours": Decimal("38"), ...}`), converting the types as it goes.
3. The rest of the script works on those rows in plain Python. pandas is used only to read and write files.

## Run order

1. **`main`**: read `--period`, load and check `config.json`, work out the period's data folder.
2. **`reconcile`**:
   1. Check config; build state rules and location → state.
   2. **`load_inputs`**: for each file `load_csv` → `validate`; then `check_time_clock`, `parse_status`, `build_gl`.
   3. **`index_payroll`**: payroll by ID; flag employees listed more than once.
   4. Group time-clock weeks and findings by employee (one pass each).
   5. **For everyone in either file** (full outer join on employee ID):
      - `employee_place` → state and GL location.
      - `compute_pay` → expected reg/OT and pay, split at termination (Decimal, rounded half-up per employee).
      - `detect_issues` → issues with their wording.
      - `post_or_hold` → amount to post, and anything held.
   6. **`build_entry`**: debit each wage expense account, credit Wages Payable; stop if debits ≠ credits.
3. **`write_outputs`**: `employees.csv`, `issues.csv`, `journal_entry.csv`, `held.csv`, `findings.csv`, `report.md` in `output/<period>/`.

## Tests (`tests/test_recon.py`, 50 total)

Run with `python -m pytest` (add `-v` to list each by name). Tests that change data copy the real files to a temporary folder first, so `data/` is never modified.

**Correct employees (3)**
| # | Test | What it checks |
|---|---|---|
| 1–2 | `test_correct_employees_not_flagged[E1002, E1004]` | Jonas and Tom match and have no issues |
| 3 | `test_tom_weekly_ot` | Tom: 75 reg / 1 OT, $1,224.00 (weekly OT calculated right) |

**Discrepancies in this period's data (7)**
| # | Test | What it checks |
|---|---|---|
| 4 | `test_maya_weekly_ot_is_per_week_not_per_period` | Maya: 78 / 4 (not 80 / 2); configuration issue; +$44.00 |
| 5 | `test_priya_co_daily_ot_in_40_hour_week` | Priya: 74.5 / 1.5 from the 13.5-hr day; product gap; +$16.13; wording uses her state |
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

**OT rules (6)**
| # | Test | What it checks |
|---|---|---|
| 13 | `test_georgia_has_no_daily_ot` | A 13.5-hr day in GA produces no OT |
| 14 | `test_overlap_rule_counts_hours_once` | CO 44-hr week with a 13.5-hr day → 4 OT, not 5.5 (COMPS Rule 4.1.2) |
| 15 | `test_mixed_ot_causes_split` | Missed daily OT in one week and weekly OT in the other: weekly $40.00 (config) + daily $10.00 (product gap) = full $50.00 gap |
| 16 | `test_overlap_week_is_weekly_not_daily` | When weekly OT covers the daily OT, it's a setup issue only |
| 17 | `test_ot_overpaid_wording` | Payroll paid OT that isn't due: `ot_overpaid`, −$30.00, no "paid as regular" wording |
| 18 | `test_split_at_termination_without_files` | `compute_pay` on its own (no CSVs): Dana's $363.00 posted / $297.00 after termination |

**Paths this period's data doesn't hit (4)**
| # | Test | What it checks |
|---|---|---|
| 19 | `test_clock_only_employee_held` | Employee in time clock but not payroll: decision needed, held (no amount, no rate); rest of the entry unchanged |
| 20 | `test_conflicting_rows_held` | Two different rows for the same week: conflict, held at payroll's figure |
| 21 | `test_payroll_duplicate_held` | Employee listed twice in payroll: data issue, held |
| 22 | `test_location_state_mismatch_held` | Time-clock location doesn't match payroll state: data issue, held |

**Validation (17)**
| # | Test | What it checks |
|---|---|---|
| 23 | `test_missing_file_clear_error` | Missing file → clear "file not found" message |
| 24 | `test_empty_file_clear_error` | Empty file → clear "file is empty" message |
| 25 | `test_missing_column_fails_loudly` | Missing required column → run stops, names the column |
| 26 | `test_extra_column_reported` | Unexpected column → finding recorded; results unchanged |
| 27 | `test_bad_rows_excluded_and_reported` | Unknown location, week outside the period, impossible hours, negative hours → each excluded with a finding |
| 28–32 | `test_non_finite_numbers_rejected[nan, NaN, inf, -Infinity, sNaN]` | Non-finite hours and rate → `invalid_value` finding, rows excluded, no crash |
| 33 | `test_blank_id_rejected` | Blank IDs excluded with a finding, not merged into one made-up employee |
| 34 | `test_payroll_id_format_names_payroll` | A lowercase payroll ID is reported as a payroll problem, not a time-clock one |
| 35 | `test_zero_rate_rejected` | Pay rate of 0 → row excluded with a finding |
| 36–39 | `test_bad_status_rejected[...]` | "Terminated" with no date, "Active" with a date, unknown status, impossible date → rejected |

**GL mapping (2)**
| # | Test | What it checks |
|---|---|---|
| 40 | `test_gl_duplicate_same_account_noted` | Same mapping listed twice → finding; entry unchanged |
| 41 | `test_gl_conflict_held_not_guessed` | Two accounts for one location/dept → affected employee held, not posted to a guess |

**State rules in one place (3)**
| # | Test | What it checks |
|---|---|---|
| 42 | `test_adding_a_state_in_one_place` | Adding TX to `states` only: a TX employee appears (held for the missing GL account), doesn't vanish |
| 43 | `test_two_locations_in_one_state` | A second CO location posts to its own GL account |
| 44 | `test_ot_multiplier_per_state` | A state with a 2× OT multiplier: 44 hrs at $15 = $720.00 |

**Config (2)**
| # | Test | What it checks |
|---|---|---|
| 45 | `test_config_missing_setting_clear_error` | Missing setting → clear message naming it |
| 46 | `test_config_location_in_two_states` | A location listed under two states → clear message |

**Command line and report (4)**
| # | Test | What it checks |
|---|---|---|
| 47 | `test_cli_writes_period_folder` | `--period 2026-10-05` writes all 6 files to `output/2026-10-05/`; report shows period and generation time |
| 48 | `test_cli_missing_period_folder_exits_cleanly` | A period with no data folder exits with a one-line error, not a crash |
| 49 | `test_cli_config_typo_exits_cleanly` | A typo in a `config.json` setting exits with a one-line error, not a traceback |
| 50 | `test_held_heading_counts_unpriced_employees` | Report heading says when held employees have no rate to price them |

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
| 2026-12-06 | Tests added for clock-only employees, conflicting rows and every change above: 30 passing | Paths not hit by this period's data were untested |
| 2026-12-08 | `validate` rejects non-finite decimals (NaN, Infinity): 35 passing | `Decimal()` accepts NaN/Infinity; NaN crashed the negative check and an Infinity rate passed as "positive" |
| 2026-12-08 | Code review round: state rules moved to one `states` block (per-state OT multiplier, several locations per state); mixed weekly/daily OT reported separately; `ot_overpaid` issue; blank IDs rejected; GL mapping duplicates noted and conflicts held; ID message names the right system; held total notes unpriced employees; config checked on load; `reconcile()` split into job functions; one-pass lookups; pandas only for file I/O. 50 passing. Each new test checked to fail with its fix removed. All dollar figures unchanged | External code review (see AI log) |
| Considered, not done | Flag a termination date that falls inside a week (e.g. Dana: 10/09 inside the 10/05–10/11 week) | Kept as a note in the controller ask instead |
| Considered, not done | Detect each input file from its headers instead of fixed names | Nice to have, not a bug; listed in limits and next steps |
| Note | Script is ~520 lines (was ~340) | Splitting into job functions and per-state rules added lines; the 150–250 target was a guide |
