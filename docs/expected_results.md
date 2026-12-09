# Expected Results (hand-verified test targets)

Pay period 2026-10-05 to 2026-10-18. Worked out by hand before any code was written, then cross-checked with Python `Decimal`. `tests/test_recon.py` asserts these numbers.

## Rules applied

- Weekly OT: hours over 40 in a week, paid at 1.5×. OT is calculated **per week**, not across the two-week period.
- Colorado daily OT: hours over 12 in a single day are OT **even if the week is 40 hours or less** (the assignment's own example: 40-hr week with a 13.5-hr day = 38.5 reg + 1.5 OT). Georgia has no daily rule.
- OT hours replace regular hours; they are not added on top.
- Gross = reg × rate + OT × rate × 1.5, rounded per employee to the cent using **ROUND_HALF_UP**.

## Per-employee expected results

| Emp                                    | Time clock (wk1 + wk2)              | Expected reg / OT | Payroll reg / OT | Expected pay                | Payroll pay | Δ $       | Classification                                         |
| -------------------------------------- | ----------------------------------- | ----------------- | ---------------- | --------------------------- | ----------- | --------- | ------------------------------------------------------ |
| E1001 Maya Okafor (CO Kitchen, $22.00) | 38 + 44                             | 78 / 4            | 82 / 0           | 1,848.00                    | 1,804.00    | +44.00    | Configuration issue                                    |
| E1002 Jonas Reyes (CO FOH, $15.00)     | 30 + 32                             | 62 / 0            | 62 / 0           | 930.00                      | 930.00      | 0         | None (correct, not flagged)                            |
| E1003 Priya Nair (CO Kitchen, $21.50)  | 40 (13.5-hr day) + 36               | 74.5 / 1.5        | 76 / 0           | 1,650.13                    | 1,634.00    | +16.13    | Product/integration gap                                |
| E1004 Tom Alvarez (GA Kitchen, $16.00) | 35 + 41                             | 75 / 1            | 75 / 1           | 1,224.00                    | 1,224.00    | 0         | None (correct, not flagged)                            |
| E1005 Keisha Boyd (GA FOH, $14.00)     | 28 + 29                             | 57 / 0            | 57 / 0           | 798.00                      | 798.00      | 0         | Data issue ($0): ID `e1005`; name Boyd vs Boyd-Lang    |
| E1006 Luis Ortega (GA Kitchen, $20.00) | 36 + 37 (duplicate wk1 row removed) | 73 / 0            | 73 / 0           | 1,460.00                    | 1,460.00    | 0         | Data issue ($0): duplicate row                         |
| E1007 Dana Whitfield (CO FOH, $16.50)  | 22 + 18                             | 40 / 0            | 22 / 0           | 363.00 posted + 297.00 held | 363.00      | +297.00   | Decision needed from customer                          |
| E1008 Sam Patel (GA Prep, $18.00)      | none                                | n/a               | 80 / 0           | held                        | 1,440.00    | −1,440.00 | Decision needed + configuration issue (no GL for Prep) |

## Math for flagged rows

- **Maya:** wk1 38 → 38 reg / 0 OT; wk2 44 → 40 reg / 4 OT. 78 × 22.00 = 1,716.00; 4 × 22.00 × 1.5 = 132.00; total **1,848.00**. Payroll: 82 × 22.00 = 1,804.00. Δ +44.00.
- **Priya:** wk1 40 hrs with a 13.5-hr day → 38.5 reg / 1.5 OT; wk2 36 → 36 reg. 74.5 × 21.50 = 1,601.75; 1.5 × 21.50 × 1.5 = 48.375; total 1,650.125 → **1,650.13**. Payroll: 76 × 21.50 = 1,634.00. Δ +16.13.
- **Dana:** week 2 (starts 10/12) is after her 10/09 termination. 18 × 16.50 = **297.00** held.
- **Sam:** 80 × 18.00 = **1,440.00** paid with no time-clock hours. Held.
- **Tom (correct):** 75 × 16.00 = 1,200.00; 1 × 16.00 × 1.5 = 24.00; total 1,224.00.

## Expected journal entry

| Account                | Employees                      | Debit               |
| ---------------------- | ------------------------------ | ------------------- |
| 6110 DEN Kitchen       | Maya 1,848.00 + Priya 1,650.13 | 3,498.13            |
| 6120 DEN FOH           | Jonas 930.00 + Dana wk1 363.00 | 1,293.00            |
| 6210 ATL Kitchen       | Tom 1,224.00 + Luis 1,460.00   | 2,684.00            |
| 6220 ATL FOH           | Keisha 798.00                  | 798.00              |
| **2100 Wages Payable** |                                | **Credit 8,273.13** |

**Held out: 1,737.00** (Dana 297.00 + Sam 1,440.00).

**Tie-out:** register 9,653.00 + 44.00 + 16.13 + 297.00 = 10,010.13 = 8,273.13 posted + 1,737.00 held.

## Assumptions (not stated in the assignment)

- CO → DEN, GA → ATL (payroll has state, not location).
- Overlapping daily and weekly OT in one week: OT = max(daily OT, weekly OT), so no hour counts twice. This matches Colorado's rule that the larger payment applies (COMPS Order Rule 4.1.2).
- Dana's week 1 runs through 10/11, after her 10/09 termination; without daily data the 22 hrs are posted as-is (they match payroll).
- Posting corrected amounts assumes Maya's and Priya's $60.13 is paid via rerun or off-cycle.
