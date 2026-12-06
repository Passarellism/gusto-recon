"""Reconcile time-clock hours to payroll and build the GL journal entry.

Usage:  python recon.py --period 2026-10-05 [--config config.json]
Reads data/<period>/ and writes output/<period>/ (folders set in config).
Pipeline: load -> validate/normalize -> dedupe -> join -> recalculate -> classify -> journal entry -> outputs.
Every normalization and validation problem is recorded as a finding; nothing is fixed silently.
"""
import argparse
import decimal
import json
import re
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

ZERO, CENT = Decimal("0.00"), Decimal("0.01")
DATA, CONFIG, PRODUCT, DECISION = ("Data issue", "Configuration issue",
                                   "Product or integration gap", "Decision needed from customer")

# Issue catalog: classification, reasoning template, what to check to confirm.
ISSUES = {
    "weekly_ot": (CONFIG, "Total hours match ({tc_total}), but payroll paid {pr_ot} OT hrs vs {exp_ot} expected: hours over "
                  "{weekly} in a week were paid as regular. Hours imported correctly, so the pay setup is the likely cause.",
                  "Employee's OT eligibility / pay type in payroll, and that the synced weekly rows arrived as sent."),
    "daily_ot": (PRODUCT, "{state} requires OT for hours over {daily} in a day ({max_daily} hrs in week of {week}), but the "
                 "sync sends only weekly totals, so payroll cannot see or apply daily OT.",
                 "Daily punches for that week in the time-tracking tool; whether daily OT has ever been applied for {state} staff."),
    "hours": (DATA, "Total hours differ (time clock {tc_total} vs payroll {pr_total}) and no pay rule explains the difference.",
              "Time-clock edits or approvals after the export, and manual edits in payroll."),
    "post_term": (DECISION, "{hours} hrs recorded in week(s) starting after the {term} termination date. Either the hours "
                  "were worked (must be paid, termination date is wrong) or the clock was not deactivated.",
                  "Manager confirmation and the daily punches for those dates."),
    "payroll_only": (DECISION, "Paid {pr_total} hrs in payroll with no time-clock records to support them.",
                     "Whether the employee is salaried / not tracked, missing from the sync, or should not be paid."),
    "clock_only": (DECISION, "Hours in the time clock ({tc_total}) but no payroll record, so no rate or department.",
                   "Whether the employee was hired in payroll and missed this run."),
    "conflict": (DECISION, "Conflicting time-clock rows for the same week; cannot tell which is correct.",
                 "The time-tracking tool's record for that week."),
    "payroll_duplicate": (DATA, "Employee appears {count} times in the payroll register; cannot tell which row was paid.",
                          "The payroll run for duplicate employee records or a double import."),
    "location": (DATA, "Time-clock location {tc_location} does not match payroll state {state} (expected {location}). "
                 "The GL account and OT rules depend on which is right.",
                 "Where the employee actually worked, and their work state in payroll."),
    "unmapped_dept": (CONFIG, "Department '{dept}' at {location} has no wage expense account, so this pay cannot be posted.",
                      "Which GL account the customer uses for {dept}, and whether the department is correct."),
    "name": (DATA, "Name differs between systems ('{tc_name}' vs '{pr_name}'). Matched on ID; pay is not affected.",
             "Legal name on the employee record; update the other system so names match."),
    "id_format": (DATA, "Time-clock ID '{raw}' differs from payroll format; normalized to {emp_id} to match. Pay not affected.",
                  "ID format in the time-tracking tool; fix at the source so future syncs match."),
    "duplicate": (DATA, "Week of {week} appears {count} times in the time-clock export; counted once. Pay not affected.",
                  "Whether the export or sync is double-sending rows."),
}
HOLD = {"payroll_only", "clock_only", "conflict", "payroll_duplicate", "location", "unmapped_dept"}


def to_hours(d):
    return format(d.normalize(), "f")


def finding(findings, source, emp_id, check, detail):
    findings.append(dict(source=source, emp_id=emp_id, check=check, detail=detail))


def load_csv(path, source, findings):
    """Read every column as text so nothing is coerced silently; snake_case headers; trim whitespace."""
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    except FileNotFoundError:
        raise ValueError(f"{source}: file not found at {path}") from None
    except pd.errors.EmptyDataError:
        raise ValueError(f"{source}: file is empty ({path})") from None
    renamed = {h: re.sub(r"\s+", "_", h.strip().lower()) for h in df.columns}
    for old, new in renamed.items():
        if old != new:
            finding(findings, source, "", "header", f"Header '{old}' renamed to '{new}'")
    df = df.rename(columns=renamed)
    for col in df.columns:
        stripped = df[col].str.strip()
        if (stripped != df[col]).any():
            finding(findings, source, "", "whitespace", f"Trimmed whitespace in '{col}'")
        df[col] = stripped
    return df


def validate(df, schema, source, findings):
    """Check columns, types and allowed values from config. Bad rows are excluded and reported."""
    missing = set(schema["columns"]) - set(df.columns)
    if missing:
        raise ValueError(f"{source}: missing required columns {sorted(missing)}")
    for extra in sorted(set(df.columns) - set(schema["columns"])):
        finding(findings, source, "", "extra_column", f"Unexpected column '{extra}' ignored")
    rows = []
    for _, raw in df.iterrows():
        row, ok = dict(raw), True
        for col, kind in schema["columns"].items():
            val = row[col]
            try:
                if kind == "id":
                    row[col] = val.upper()
                    if row[col] != val:
                        finding(findings, source, row[col], "id_format", val)
                elif kind in ("decimal", "positive"):
                    row[col] = Decimal(val)
                elif kind == "date":
                    row[col] = date.fromisoformat(val)
            except (InvalidOperation, ValueError):
                finding(findings, source, row.get("emp_id", ""), "invalid_value",
                        f"{col}='{val}' is not a valid {kind}; row excluded")
                ok = False
                continue
            if (kind == "decimal" and row[col] < 0) or (kind == "positive" and row[col] <= 0):
                rule = "negative" if kind == "decimal" else "zero or negative"
                finding(findings, source, row.get("emp_id", ""), "invalid_value", f"{col}='{val}' is {rule}; row excluded")
                ok = False
        for col, allowed in schema.get("allowed", {}).items():
            if row[col] not in allowed:
                finding(findings, source, row.get("emp_id", ""), "not_allowed",
                        f"{col}='{row[col]}' not in {allowed}; row excluded")
                ok = False
        if ok:
            rows.append(row)
    return rows


def check_time_clock(rows, start, end, limits, findings):
    """Period, impossible-hours and duplicate checks. Returns clean rows and IDs with conflicting weeks."""
    clean, seen, conflicts = [], {}, set()
    for r in rows:
        problem = None
        if (r["week_start"] - start).days % 7 or r["week_start"] < start or r["week_start"] + timedelta(6) > end:
            problem = f"week_start {r['week_start']} is not a week inside the pay period"
        elif (r["max_daily_hours"] > limits["max_daily_hours"] or r["total_hours"] > limits["max_weekly_hours"]
              or r["max_daily_hours"] > r["total_hours"] or r["total_hours"] > 7 * r["max_daily_hours"]):
            problem = f"impossible hours (total {r['total_hours']}, max daily {r['max_daily_hours']})"
        if problem:
            finding(findings, "time_clock", r["emp_id"], "invalid_row", problem + "; row excluded")
            continue
        key = (r["emp_id"], r["week_start"])
        if key in seen:
            same = all(seen[key][c] == r[c] for c in ("total_hours", "max_daily_hours"))
            finding(findings, "time_clock", r["emp_id"], "duplicate" if same else "conflict", str(r["week_start"]))
            if not same:
                conflicts.add(r["emp_id"])
            continue
        seen[key] = r
        clean.append(r)
    return clean, conflicts


def parse_status(rows, findings):
    """Split 'Active' / 'Terminated YYYY-MM-DD' into status + termination date. Anything else is excluded."""
    clean = []
    for r in rows:
        m = re.fullmatch(r"Active|Terminated\s+(\d{4}-\d{2}-\d{2})", r["status"])
        try:
            r["term_date"] = date.fromisoformat(m.group(1)) if m and m.group(1) else None
        except ValueError:
            m = None
        if not m:
            finding(findings, "payroll", r["emp_id"], "invalid_value",
                    f"status '{r['status']}' must be 'Active' or 'Terminated YYYY-MM-DD'; row excluded")
            continue
        clean.append(r)
    return clean


def split_week(total, max_daily, state, ot_cfg):
    """Regular/OT for one week. OT replaces regular hours; overlap rule: OT = max(daily OT, weekly OT)."""
    weekly_ot = max(ZERO, total - ot_cfg["weekly_threshold_hours"])
    threshold = ot_cfg["daily_threshold_hours_by_state"].get(state)
    daily_ot = max(ZERO, max_daily - threshold) if threshold is not None else ZERO
    ot = max(weekly_ot, daily_ot)
    return total - ot, ot, daily_ot > weekly_ot


def reconcile(cfg, period_start, data_dir):
    findings, rnd = [], getattr(decimal, cfg["rounding"])
    money = lambda x: x.quantize(CENT, rounding=rnd)
    sch, names, ot_cfg = cfg["schemas"], cfg["file_names"], cfg["overtime"]
    mult = Decimal(ot_cfg["multiplier"])
    start = period_start
    end = start + timedelta(cfg["pay_period_days"] - 1)
    load = lambda key: validate(load_csv(Path(data_dir) / names[key], key, findings), sch[key], key, findings)
    tc, conflicts = check_time_clock(load("time_clock"), start, end, cfg["limits"], findings)
    pr = parse_status(load("payroll"), findings)
    gl = {(g["location"], g["dept"]): g["wage_expense_account"] for g in load("gl_mapping")}

    pr_counts = pd.Series([r["emp_id"] for r in pr], dtype=str).value_counts()
    pr_dups = {i: int(n) for i, n in pr_counts.items() if n > 1}
    for emp_id, n in pr_dups.items():
        finding(findings, "payroll", emp_id, "payroll_duplicate", f"appears {n} times")
    pr_by_id = {}
    for r in pr:
        pr_by_id.setdefault(r["emp_id"], r)  # keep the first row; the employee is held below

    # Full outer join on normalized ID (indicator shows which side each employee came from).
    tc_ids = pd.DataFrame({"emp_id": sorted({r["emp_id"] for r in tc})}, dtype=str)
    pr_ids = pd.DataFrame({"emp_id": sorted(pr_by_id)}, dtype=str)
    joined = tc_ids.merge(pr_ids, on="emp_id", how="outer", indicator=True)
    loc_to_state = {v: k for k, v in cfg["state_to_location"].items()}

    employees, issues, je, held = [], [], {}, []
    for emp_id, side in zip(joined["emp_id"], joined["_merge"]):
        weeks = sorted((r for r in tc if r["emp_id"] == emp_id), key=lambda r: r["week_start"])
        p = pr_by_id.get(emp_id)
        state = p["state"] if p else loc_to_state.get(weeks[0]["location"])
        location = cfg["state_to_location"].get(state)
        name = p["name"] if p else weeks[0]["name"]
        ctx = dict(emp_id=emp_id, state=state, location=location, weekly=ot_cfg["weekly_threshold_hours"],
                   daily=ot_cfg["daily_threshold_hours_by_state"].get(state), dept=p["dept"] if p else "")
        exp_reg = exp_ot = pre_reg = pre_ot = post_hours = ZERO
        daily_weeks = []
        for w in weeks:
            reg, ot, daily_driven = split_week(w["total_hours"], w["max_daily_hours"], state, ot_cfg)
            exp_reg, exp_ot = exp_reg + reg, exp_ot + ot
            if daily_driven:
                daily_weeks.append(w)
            if p and p["term_date"] and w["week_start"] > p["term_date"]:
                post_hours += w["total_hours"]
            else:
                pre_reg, pre_ot = pre_reg + reg, pre_ot + ot
        ctx.update(tc_total=to_hours(exp_reg + exp_ot), exp_ot=to_hours(exp_ot))
        row = dict(emp_id=emp_id, name=name, tc_reg=exp_reg, tc_ot=exp_ot, pr_reg=None, pr_ot=None,
                   expected_pay=None, payroll_pay=None)
        found = []  # (issue key, dollar effect, template values)

        def add(key, dollars=ZERO, **extra):
            found.append((key, dollars, {**ctx, **extra}))

        if p:
            rate = p["rate"]
            pay = lambda reg, ot: reg * rate + ot * rate * mult
            pr_pay, exp_pay = money(pay(p["reg_hours"], p["ot_hours"])), money(pay(exp_reg, exp_ot))
            pre_pay = money(pay(pre_reg, pre_ot))
            pr_total = p["reg_hours"] + p["ot_hours"]
            ctx.update(pr_total=to_hours(pr_total), pr_ot=to_hours(p["ot_hours"]), pr_name=p["name"])
            row.update(pr_reg=p["reg_hours"], pr_ot=p["ot_hours"], expected_pay=exp_pay, payroll_pay=pr_pay)
        if side == "right_only":
            add("payroll_only", -pr_pay)
        elif side == "left_only":
            add("clock_only")
        else:
            tc_locations = sorted({w["location"] for w in weeks} - {location})
            if tc_locations:
                add("location", tc_location=", ".join(tc_locations))
            if post_hours:
                add("post_term", exp_pay - pre_pay, hours=to_hours(post_hours), term=p["term_date"])
            if (pre_reg, pre_ot) != (p["reg_hours"], p["ot_hours"]):
                if pre_reg + pre_ot != pr_total:
                    add("hours", pre_pay - pr_pay)
                elif daily_weeks:
                    w = daily_weeks[0]
                    add("daily_ot", pre_pay - pr_pay, max_daily=to_hours(w["max_daily_hours"]), week=w["week_start"])
                else:
                    add("weekly_ot", pre_pay - pr_pay)
            if weeks[0]["name"].casefold() != p["name"].casefold():
                add("name", tc_name=weeks[0]["name"])
        if emp_id in conflicts:
            add("conflict")
        if emp_id in pr_dups:
            add("payroll_duplicate", count=pr_dups[emp_id])
        raw_ids = sorted({f["detail"] for f in findings if f["emp_id"] == emp_id and f["check"] == "id_format"})
        if raw_ids:
            add("id_format", raw="', '".join(raw_ids))
        dup_weeks = [f["detail"] for f in findings if f["emp_id"] == emp_id and f["check"] == "duplicate"]
        for wk in sorted(set(dup_weeks)):
            add("duplicate", week=wk, count=dup_weeks.count(wk) + 1)
        account = gl.get((location, p["dept"])) if p else None
        if p and account is None:
            add("unmapped_dept")

        # Posting: hold everything we cannot support; otherwise post pre-termination pay and hold the rest.
        keys = {k for k, _, _ in found}
        if keys & HOLD:
            amount = exp_pay if (p and weeks and "conflict" not in keys) else (pr_pay if p else None)
            reason = " ".join(ISSUES[k][1].format(**c) for k, _, c in found if k in HOLD)
            held.append(dict(emp_id=emp_id, name=name, amount=amount, reason=reason))
        elif p:
            je[account] = je.get(account, ZERO) + pre_pay
            if exp_pay - pre_pay:
                post_ctx = next(c for k, _, c in found if k == "post_term")
                held.append(dict(emp_id=emp_id, name=name, amount=exp_pay - pre_pay,
                                 reason=ISSUES["post_term"][1].format(**post_ctx)))
        for key, dollars, c in found:
            cls, why, check = ISSUES[key]
            issues.append(dict(emp_id=emp_id, name=name, issue=key, classification=cls, dollar_effect=dollars,
                               reasoning=why.format(**c), check=check.format(**c)))
        row["status"] = "flagged" if found else "matches"
        employees.append(row)

    debits = sum(je.values(), ZERO)
    entry = [dict(account=a, description="Wage expense", debit=v, credit=ZERO) for a, v in sorted(je.items())]
    entry.append(dict(account=cfg["wages_payable_account"], description="Wages payable", debit=ZERO, credit=debits))
    assert sum(e["debit"] for e in entry) == sum(e["credit"] for e in entry), "Journal entry does not balance"
    return dict(period=(start, end), employees=employees, issues=issues, journal_entry=entry, held=held,
                findings=findings)


def write_outputs(result, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("employees", "issues", "journal_entry", "held", "findings"):
        pd.DataFrame(result[name]).to_csv(out / f"{name}.csv", index=False)
    emp, iss, je, held = (pd.DataFrame(result[k]) for k in ("employees", "issues", "journal_entry", "held"))
    md = lambda df: df.to_markdown(index=False, disable_numparse=True) if len(df) else "None."
    matched = emp[emp.status == "matches"]
    start, end = result["period"]
    held_total = sum((a for a in (held.amount if len(held) else []) if a is not None), ZERO)
    lines = ["# Reconciliation report", "",
             f"Pay period {start} to {end}. Generated {datetime.now():%Y-%m-%d %H:%M}.", "",
             f"{len(matched)} of {len(emp)} employees match with no issues: {', '.join(matched.name) or 'none'}.", "",
             "## All employees", "", md(emp), "",
             "## Discrepancies", "", md(iss.drop(columns=["check"])) if len(iss) else "None.", "",
             "## What to check", "", md(iss[["emp_id", "issue", "check"]]) if len(iss) else "None.", "",
             "## Proposed journal entry", "", md(je), "",
             f"## Held out (total {held_total})", "", md(held), "",
             "## All findings", "", md(pd.DataFrame(result["findings"])), ""]
    (out / "report.md").write_text("\n".join(lines))
    return out / "report.md"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Reconcile time-clock hours to payroll for one pay period.")
    parser.add_argument("--period", required=True, help="Pay period start date, YYYY-MM-DD (also the data folder name)")
    parser.add_argument("--config", default="config.json")
    args = parser.parse_args(argv)
    try:
        cfg = json.loads(Path(args.config).read_text())
        start = date.fromisoformat(args.period)
        result = reconcile(cfg, start, Path(cfg["data_dir"]) / args.period)
    except (ValueError, FileNotFoundError) as err:
        sys.exit(f"Error: {err}")
    print(write_outputs(result, Path(cfg["output_dir"]) / args.period).read_text())


if __name__ == "__main__":
    main()
