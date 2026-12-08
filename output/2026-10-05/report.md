# Reconciliation report

Pay period 2026-10-05 to 2026-10-18. Generated 2026-12-08 15:50.

2 of 8 employees match with no issues: Jonas Reyes, Tom Alvarez.

## All employees

| emp_id   | name             | tc_reg   | tc_ot   | pr_reg   | pr_ot   | expected_pay   | payroll_pay   | status   |
|:---------|:-----------------|:---------|:--------|:---------|:--------|:---------------|:--------------|:---------|
| E1001    | Maya Okafor      | 78.00    | 4.00    | 82       | 0       | 1848.00        | 1804.00       | flagged  |
| E1002    | Jonas Reyes      | 62.00    | 0.00    | 62       | 0       | 930.00         | 930.00        | matches  |
| E1003    | Priya Nair       | 74.50    | 1.50    | 76       | 0       | 1650.13        | 1634.00       | flagged  |
| E1004    | Tom Alvarez      | 75.00    | 1.00    | 75       | 1       | 1224.00        | 1224.00       | matches  |
| E1005    | Keisha Boyd-Lang | 57.00    | 0.00    | 57       | 0       | 798.00         | 798.00        | flagged  |
| E1006    | Luis Ortega      | 73.00    | 0.00    | 73       | 0       | 1460.00        | 1460.00       | flagged  |
| E1007    | Dana Whitfield   | 40.00    | 0.00    | 22       | 0       | 660.00         | 363.00        | flagged  |
| E1008    | Sam Patel        | 0.00     | 0.00    | 80       | 0       | 0.00           | 1440.00       | flagged  |

## Discrepancies

| emp_id   | name             | issue         | classification                | dollar_effect   | reasoning                                                                                                                                                                           |
|:---------|:-----------------|:--------------|:------------------------------|:----------------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| E1001    | Maya Okafor      | weekly_ot     | Configuration issue           | 44.00           | Total hours match (82), but 4 hrs over 40 in a week were paid as regular (payroll paid 0 OT hrs vs 4 expected). Hours imported correctly, so the pay setup is the likely cause.     |
| E1003    | Priya Nair       | daily_ot      | Product or integration gap    | 16.13           | CO requires OT for hours over 12 in a day (13.5 hrs in week of 2026-10-05; 1.5 hrs of daily OT), but the sync sends only weekly totals, so payroll cannot see or apply daily OT.    |
| E1005    | Keisha Boyd-Lang | name          | Data issue                    | 0.00            | Name differs between systems ('Keisha Boyd' vs 'Keisha Boyd-Lang'). Matched on ID; pay is not affected.                                                                             |
| E1005    | Keisha Boyd-Lang | id_format     | Data issue                    | 0.00            | Time-clock ID 'e1005' differs from the standard format; normalized to E1005 to match. Pay not affected.                                                                             |
| E1006    | Luis Ortega      | duplicate     | Data issue                    | 0.00            | Week of 2026-10-05 appears 2 times in the time-clock export; counted once. Pay not affected.                                                                                        |
| E1007    | Dana Whitfield   | post_term     | Decision needed from customer | 297.00          | 18 hrs recorded in week(s) starting after the 2026-10-09 termination date. Either the hours were worked (must be paid, termination date is wrong) or the clock was not deactivated. |
| E1008    | Sam Patel        | payroll_only  | Decision needed from customer | -1440.00        | Paid 80 hrs in payroll with no time-clock records to support them.                                                                                                                  |
| E1008    | Sam Patel        | unmapped_dept | Configuration issue           | 0.00            | Department 'Prep' at ATL has no wage expense account, so this pay cannot be posted.                                                                                                 |

## What to check

| emp_id   | issue         | check                                                                                                       |
|:---------|:--------------|:------------------------------------------------------------------------------------------------------------|
| E1001    | weekly_ot     | Employee's OT eligibility / pay type in payroll, and that the synced weekly rows arrived as sent.           |
| E1003    | daily_ot      | Daily punches for that week in the time-tracking tool; whether daily OT has ever been applied for CO staff. |
| E1005    | name          | Legal name on the employee record; update the other system so names match.                                  |
| E1005    | id_format     | ID format in the time-tracking tool; fix at the source so future syncs match.                               |
| E1006    | duplicate     | Whether the export or sync is double-sending rows.                                                          |
| E1007    | post_term     | Manager confirmation and the daily punches for those dates.                                                 |
| E1008    | payroll_only  | Whether the employee is salaried / not tracked, missing from the sync, or should not be paid.               |
| E1008    | unmapped_dept | Which GL account the customer uses for Prep, and whether the department is correct.                         |

## Proposed journal entry

| account   | description   | debit   | credit   |
|:----------|:--------------|:--------|:---------|
| 6110      | Wage expense  | 3498.13 | 0.00     |
| 6120      | Wage expense  | 1293.00 | 0.00     |
| 6210      | Wage expense  | 2684.00 | 0.00     |
| 6220      | Wage expense  | 798.00  | 0.00     |
| 2100      | Wages payable | 0.00    | 8273.13  |

## Held out (total 1737.00)

| emp_id   | name           | amount   | reason                                                                                                                                                                              |
|:---------|:---------------|:---------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| E1007    | Dana Whitfield | 297.00   | 18 hrs recorded in week(s) starting after the 2026-10-09 termination date. Either the hours were worked (must be paid, termination date is wrong) or the clock was not deactivated. |
| E1008    | Sam Patel      | 1440.00  | Paid 80 hrs in payroll with no time-clock records to support them. Department 'Prep' at ATL has no wage expense account, so this pay cannot be posted.                              |

## All findings

| source     | emp_id   | check     | detail                                                          |
|:-----------|:---------|:----------|:----------------------------------------------------------------|
| time_clock | E1005    | id_format | e1005                                                           |
| time_clock | E1005    | id_format | e1005                                                           |
| time_clock | E1006    | duplicate | 2026-10-05                                                      |
| gl_mapping |          | header    | Header 'wage expense account' renamed to 'wage_expense_account' |
