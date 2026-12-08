"""Reconcile time-clock hours to payroll and build the GL journal entry.

Usage:  python recon.py --period 2026-10-05 [--config config.json]
Reads data/<period>/ and writes output/<period>/ (folders set in config).
Pipeline: load -> validate/normalize -> dedupe -> join -> recalculate -> classify -> journal entry -> outputs.
Every normalization and validation problem is recorded as a finding; nothing is fixed silently.
Each state's rules (locations, OT thresholds, OT multiplier) live in one entry under "states" in config.json.
"""
import argparse
import decimal
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

ZERO, CENT = Decimal("0.00"), Decimal("0.01")
DATA, CONFIG, PRODUCT, DECISION = ("Data issue", "Configuration issue",
                                   "Product or integration gap", "Decision needed from customer")
SOURCE_LABEL = {"time_clock": "Time-clock", "payroll": "Payroll"}
SOURCE_SYSTEM = {"time_clock": "the time-tracking tool", "payroll": "payroll"}
REQUIRED_SETTINGS = ("data_dir", "output_dir", "pay_period_days", "file_names", "schemas", "states", "limits",
                     "rounding", "wages_payable_account")
STATE_SETTINGS = ("locations", "weekly_ot_hours", "daily_ot_hours", "ot_multiplier")

# Issue catalog: classification, reasoning template, what to check to confirm.
ISSUES = {
    "weekly_ot": (CONFIG, "Total hours match ({tc_total}), but {ot_hours} hrs over {weekly} in a week were paid as "
                  "regular (payroll paid {pr_ot} OT hrs vs {exp_ot} expected). Hours imported correctly, so the pay "
                  "setup is the likely cause.",
                  "Employee's OT eligibility / pay type in payroll, and that the synced weekly rows arrived as sent."),
    "daily_ot": (PRODUCT, "{state} requires OT for hours over {daily} in a day ({max_daily} hrs in week of {week}; "
                 "{ot_hours} hrs of daily OT), but the sync sends only weekly totals, so payroll cannot see or apply "
                 "daily OT.",
                 "Daily punches for that week in the time-tracking tool; whether daily OT has ever been applied for {state} staff."),
    "ot_overpaid": (CONFIG, "Total hours match ({tc_total}), but payroll paid {pr_ot} OT hrs when the time clock "
                    "supports only {exp_ot}.",
                    "Employee's pay type and OT settings in payroll, and any OT entered manually for this run."),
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
    "location": (DATA, "Time-clock location {tc_location} does not match payroll state {state} ({state_locations}). "
                 "The GL account and OT rules depend on which is right.",
                 "Where the employee actually worked, and their work state in payroll."),
    "unmapped_dept": (CONFIG, "Department '{dept}' at {location} has no wage expense account, so this pay cannot be posted.",
                      "Which GL account the customer uses for {dept}, and whether the department is correct."),
    "gl_conflict": (CONFIG, "The GL mapping lists more than one account for '{dept}' at {location} ({accounts}), so "
                    "this pay cannot be posted.",
                    "Which account the customer uses for {dept} at {location}; correct the GL mapping."),
    "name": (DATA, "Name differs between systems ('{tc_name}' vs '{pr_name}'). Matched on ID; pay is not affected.",
             "Legal name on the employee record; update the other system so names match."),
    "id_format": (DATA, "{source} ID '{raw}' differs from the standard format; normalized to {emp_id} to match. "
                  "Pay not affected.",
                  "ID format in {system}; fix at the source so future syncs match."),
    "duplicate": (DATA, "Week of {week} appears {count} times in the time-clock export; counted once. Pay not affected.",
                  "Whether the export or sync is double-sending rows."),
}
HOLD = {"payroll_only", "clock_only", "conflict", "payroll_duplicate", "location", "unmapped_dept", "gl_conflict"}


def to_hours(d):
    return format(d.normalize(), "f")


def finding(findings, source, emp_id, check, detail):
    findings.append(dict(source=source, emp_id=emp_id, check=check, detail=detail))


def group_by_emp(rows):
    """emp_id -> that employee's rows, in the order given. One pass, so lookups don't rescan every row."""
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["emp_id"]].append(r)
    return dict(grouped)


# ---------- Config ----------
def check_config(cfg):
    """Fail with a clear message, not a traceback, if a setting is missing or the states block is inconsistent."""
    missing = [k for k in REQUIRED_SETTINGS if k not in cfg]
    if missing:
        raise ValueError(f"config.json is missing setting(s) {missing}")
    seen = {}
    for st, s in cfg["states"].items():
        gaps = [k for k in STATE_SETTINGS if k not in s]
        if gaps:
            raise ValueError(f"config.json: state {st} is missing {gaps}")
        for loc in s["locations"]:
            if loc in seen:
                raise ValueError(f"config.json: location {loc} is listed under both {seen[loc]} and {st}")
            seen[loc] = st


def state_rules(cfg):
    """Each state's rules with numbers as Decimal, plus location -> state. Built from the one 'states' block."""
    num = lambda v: None if v is None else Decimal(str(v))
    rules = {st: dict(locations=list(s["locations"]), weekly_ot_hours=num(s["weekly_ot_hours"]),
                      daily_ot_hours=num(s["daily_ot_hours"]), ot_multiplier=num(s["ot_multiplier"]))
             for st, s in cfg["states"].items()}
    loc_to_state = {loc: st for st, s in rules.items() for loc in s["locations"]}
    return rules, loc_to_state


def load_config(path):
    cfg = json.loads(Path(path).read_text())
    check_config(cfg)
    return cfg


# ---------- Load and validate ----------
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


def validate(df, schema, source, findings, allowed):
    """Check columns, types and allowed values. 'state' and 'location' values come from config's states block.
    Bad rows are excluded and reported."""
    missing = set(schema["columns"]) - set(df.columns)
    if missing:
        raise ValueError(f"{source}: missing required columns {sorted(missing)}")
    for extra in sorted(set(df.columns) - set(schema["columns"])):
        finding(findings, source, "", "extra_column", f"Unexpected column '{extra}' ignored")
    rows = []
    for raw in df.to_dict("records"):
        row, ok = dict(raw), True
        for col, kind in schema["columns"].items():
            val = row[col]
            if kind in allowed:
                if val not in allowed[kind]:
                    finding(findings, source, row.get("emp_id", ""), "not_allowed",
                            f"{col}='{val}' is not a {kind} in config.json; row excluded")
                    ok = False
                continue
            try:
                if kind == "id":
                    if not val:
                        raise ValueError  # blank IDs would all be matched together as one employee
                    row[col] = val.upper()
                    if row[col] != val:
                        finding(findings, source, row[col], "id_format", val)
                elif kind in ("decimal", "positive"):
                    d = Decimal(val)
                    if not d.is_finite():  # Decimal() accepts "NaN" and "Infinity"
                        raise InvalidOperation
                    row[col] = d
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
        for col, values in schema.get("allowed", {}).items():
            if row[col] not in values:
                finding(findings, source, row.get("emp_id", ""), "not_allowed",
                        f"{col}='{row[col]}' not in {values}; row excluded")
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


def build_gl(rows, findings):
    """(location, dept) -> account. A key listed twice with the same account is noted; with different accounts it
    is a conflict, and employees on that key are held rather than posted to a guess."""
    accounts = defaultdict(list)
    for g in rows:
        accounts[(g["location"], g["dept"])].append(g["wage_expense_account"])
    gl, conflicts = {}, {}
    for (loc, dept), accts in accounts.items():
        if len(set(accts)) > 1:
            conflicts[(loc, dept)] = sorted(set(accts))
            finding(findings, "gl_mapping", "", "conflict", f"{loc} {dept} maps to {sorted(set(accts))}; not posted")
        else:
            gl[(loc, dept)] = accts[0]
            if len(accts) > 1:
                finding(findings, "gl_mapping", "", "duplicate", f"{loc} {dept} listed {len(accts)} times (same account)")
    return gl, conflicts


def load_inputs(cfg, start, end, data_dir, findings, allowed):
    """Job 1: load and check the three files."""
    names, sch = cfg["file_names"], cfg["schemas"]
    load = lambda key: validate(load_csv(Path(data_dir) / names[key], key, findings), sch[key], key, findings, allowed)
    tc, conflicts = check_time_clock(load("time_clock"), start, end, cfg["limits"], findings)
    pr = parse_status(load("payroll"), findings)
    gl, gl_conflicts = build_gl(load("gl_mapping"), findings)
    return tc, conflicts, pr, gl, gl_conflicts


def index_payroll(pr, findings):
    """Job 2: payroll by ID (first row kept; duplicates are flagged and held)."""
    dups = {i: n for i, n in Counter(r["emp_id"] for r in pr).items() if n > 1}
    for emp_id, n in sorted(dups.items()):
        finding(findings, "payroll", emp_id, "payroll_duplicate", f"appears {n} times")
    by_id = {}
    for r in pr:
        by_id.setdefault(r["emp_id"], r)
    return by_id, dups


# ---------- Rules and pay ----------
def split_week(total, max_daily, rules):
    """Regular/OT for one week under one state's rules. OT replaces regular hours.
    OT = max(daily OT, weekly OT): the larger payment applies (Colorado COMPS Order Rule 4.1.2).
    Returns (regular, OT, weekly-rule OT alone, whether daily OT drove the week)."""
    weekly_ot = max(ZERO, total - rules["weekly_ot_hours"])
    threshold = rules["daily_ot_hours"]
    daily_ot = max(ZERO, max_daily - threshold) if threshold is not None else ZERO
    ot = max(weekly_ot, daily_ot)
    return total - ot, ot, weekly_ot, daily_ot > weekly_ot


def employee_place(weeks, p, rules, loc_to_state):
    """Work state and GL location. Location comes from the time clock; a payroll-only employee uses the state's
    location when it has just one. None when it can't be determined (held via the location / GL checks)."""
    locs = sorted({w["location"] for w in weeks})
    state = p["state"] if p else loc_to_state[locs[0]]
    if len(locs) == 1:
        return state, locs[0]
    if not locs and len(rules[state]["locations"]) == 1:
        return state, rules[state]["locations"][0]
    return state, None


def compute_pay(weeks, p, rules, money):
    """Job 4: expected hours and pay, split at the termination date."""
    term = p["term_date"] if p else None
    c = dict(exp_reg=ZERO, exp_ot=ZERO, pre_reg=ZERO, pre_ot=ZERO, pre_weekly_ot=ZERO, post_hours=ZERO,
             daily_weeks=[], exp_pay=None, pre_pay=None, pr_pay=None)
    for w in weeks:
        reg, ot, weekly_ot, daily_driven = split_week(w["total_hours"], w["max_daily_hours"], rules)
        c["exp_reg"] += reg
        c["exp_ot"] += ot
        if term and w["week_start"] > term:
            c["post_hours"] += w["total_hours"]
            continue
        c["pre_reg"] += reg
        c["pre_ot"] += ot
        c["pre_weekly_ot"] += weekly_ot
        if daily_driven:
            c["daily_weeks"].append(w)
    if p:
        rate, mult = p["rate"], rules["ot_multiplier"]
        pay = lambda reg, ot: money(reg * rate + ot * rate * mult)
        c.update(exp_pay=pay(c["exp_reg"], c["exp_ot"]), pre_pay=pay(c["pre_reg"], c["pre_ot"]),
                 pr_pay=pay(p["reg_hours"], p["ot_hours"]))
    return c


# ---------- Issues ----------
def ot_issues(p, c, rules, money, add):
    """Hours or OT differ from payroll. Payroll's OT is credited to the weekly rule first; what's left is daily OT.
    The daily part is the remainder of the exact dollar gap, so the parts always add up to it."""
    p_ot, pre_ot = p["ot_hours"], c["pre_ot"]
    if (c["pre_reg"], pre_ot) == (p["reg_hours"], p_ot):
        return
    gap = c["pre_pay"] - c["pr_pay"]
    if c["pre_reg"] + pre_ot != p["reg_hours"] + p_ot:
        add("hours", gap)
        return
    if p_ot > pre_ot:
        add("ot_overpaid", gap)
        return
    weekly_h = max(ZERO, c["pre_weekly_ot"] - p_ot)
    daily_h = pre_ot - p_ot - weekly_h
    daily = {}
    if daily_h:
        w = c["daily_weeks"][0]
        daily = dict(max_daily=to_hours(w["max_daily_hours"]), week=w["week_start"], ot_hours=to_hours(daily_h))
    if not daily_h:
        add("weekly_ot", gap, ot_hours=to_hours(weekly_h))
    elif not weekly_h:
        add("daily_ot", gap, **daily)
    else:
        weekly_dollars = money(weekly_h * p["rate"] * (rules["ot_multiplier"] - 1))
        add("weekly_ot", weekly_dollars, ot_hours=to_hours(weekly_h))
        add("daily_ot", gap - weekly_dollars, **daily)


def detect_issues(emp_id, weeks, p, c, ctx, rules, money, refs, mine):
    """Job 5: which issues apply to one employee. Returns [(issue key, dollar effect, template values)]."""
    found = []

    def add(key, dollars=ZERO, **extra):
        found.append((key, dollars, {**ctx, **extra}))

    if not weeks:
        add("payroll_only", -c["pr_pay"])
    elif not p:
        add("clock_only")
    else:
        tc_locs = sorted({w["location"] for w in weeks})
        if len(tc_locs) > 1 or refs["loc_to_state"][tc_locs[0]] != p["state"]:
            add("location", tc_location=", ".join(tc_locs))
        if c["post_hours"]:
            add("post_term", c["exp_pay"] - c["pre_pay"], hours=to_hours(c["post_hours"]), term=p["term_date"])
        ot_issues(p, c, rules, money, add)
        if weeks[0]["name"].casefold() != p["name"].casefold():
            add("name", tc_name=weeks[0]["name"])
    if emp_id in refs["conflicts"]:
        add("conflict")
    if emp_id in refs["pr_dups"]:
        add("payroll_duplicate", count=refs["pr_dups"][emp_id])
    raw = sorted({(f["source"], f["detail"]) for f in mine if f["check"] == "id_format"})
    if raw:
        add("id_format", raw="', '".join(d for _, d in raw),
            source=" and ".join(sorted({SOURCE_LABEL.get(s, s) for s, _ in raw})),
            system=" and ".join(sorted({SOURCE_SYSTEM.get(s, s) for s, _ in raw})))
    dup_weeks = [f["detail"] for f in mine if f["check"] == "duplicate"]
    for wk in sorted(set(dup_weeks)):
        add("duplicate", week=wk, count=dup_weeks.count(wk) + 1)
    if p:
        key = (ctx["location"], p["dept"])
        if key in refs["gl_conflicts"]:
            add("gl_conflict", accounts=", ".join(refs["gl_conflicts"][key]))
        elif key not in refs["gl"]:
            add("unmapped_dept")
    return found


# ---------- Posting ----------
def post_or_hold(emp_id, name, found, p, weeks, c):
    """Job 6a: hold everything we cannot support; otherwise post pre-termination pay and hold the rest.
    Returns (amount to post or None, held row or None)."""
    keys = {k for k, _, _ in found}
    if keys & HOLD:
        amount = c["exp_pay"] if (p and weeks and "conflict" not in keys) else c["pr_pay"]
        reason = " ".join(ISSUES[k][1].format(**ctx) for k, _, ctx in found if k in HOLD)
        return None, dict(emp_id=emp_id, name=name, amount=amount, reason=reason)
    if not p:
        return None, None
    hold = None
    if c["exp_pay"] - c["pre_pay"]:
        ctx = next(ctx for k, _, ctx in found if k == "post_term")
        hold = dict(emp_id=emp_id, name=name, amount=c["exp_pay"] - c["pre_pay"],
                    reason=ISSUES["post_term"][1].format(**ctx))
    return c["pre_pay"], hold


def build_entry(je, payable_account):
    """Job 6b: debit each wage expense account, credit Wages Payable, and check it balances."""
    debits = sum(je.values(), ZERO)
    entry = [dict(account=a, description="Wage expense", debit=v, credit=ZERO) for a, v in sorted(je.items())]
    entry.append(dict(account=payable_account, description="Wages payable", debit=ZERO, credit=debits))
    if sum(e["debit"] for e in entry) != sum(e["credit"] for e in entry):
        raise RuntimeError("Journal entry does not balance")
    return entry


# ---------- Main logic ----------
def reconcile(cfg, period_start, data_dir):
    check_config(cfg)
    rules, loc_to_state = state_rules(cfg)
    rnd = getattr(decimal, cfg["rounding"])
    money = lambda x: x.quantize(CENT, rounding=rnd)
    start, end = period_start, period_start + timedelta(cfg["pay_period_days"] - 1)
    findings = []

    allowed = {"state": set(rules), "location": set(loc_to_state)}
    tc, conflicts, pr, gl, gl_conflicts = load_inputs(cfg, start, end, data_dir, findings, allowed)
    pr_by_id, pr_dups = index_payroll(pr, findings)
    tc_weeks = group_by_emp(sorted(tc, key=lambda r: r["week_start"]))   # Job 3: match the two sides
    findings_by_emp = group_by_emp(findings)
    refs = dict(conflicts=conflicts, pr_dups=pr_dups, gl=gl, gl_conflicts=gl_conflicts, loc_to_state=loc_to_state)

    employees, issues, je, held = [], [], defaultdict(lambda: ZERO), []
    for emp_id in sorted(tc_weeks.keys() | pr_by_id.keys()):   # everyone in either file (full outer join)
        weeks, p = tc_weeks.get(emp_id, []), pr_by_id.get(emp_id)
        state, location = employee_place(weeks, p, rules, loc_to_state)
        r = rules[state]
        c = compute_pay(weeks, p, r, money)
        name = p["name"] if p else weeks[0]["name"]
        ctx = dict(emp_id=emp_id, state=state, location=location or "an unknown location",
                   state_locations=", ".join(r["locations"]), weekly=to_hours(r["weekly_ot_hours"]),
                   daily=to_hours(r["daily_ot_hours"]) if r["daily_ot_hours"] is not None else None,
                   dept=p["dept"] if p else "", tc_total=to_hours(c["pre_reg"] + c["pre_ot"]),
                   exp_ot=to_hours(c["pre_ot"]))
        if p:
            ctx.update(pr_total=to_hours(p["reg_hours"] + p["ot_hours"]), pr_ot=to_hours(p["ot_hours"]),
                       pr_name=p["name"])
        found = detect_issues(emp_id, weeks, p, c, ctx, r, money, refs, findings_by_emp.get(emp_id, []))
        posted, hold = post_or_hold(emp_id, name, found, p, weeks, c)
        if posted is not None:
            je[gl[(location, p["dept"])]] += posted
        if hold:
            held.append(hold)
        for key, dollars, vals in found:
            cls, why, check = ISSUES[key]
            issues.append(dict(emp_id=emp_id, name=name, issue=key, classification=cls, dollar_effect=dollars,
                               reasoning=why.format(**vals), check=check.format(**vals)))
        employees.append(dict(emp_id=emp_id, name=name, tc_reg=c["exp_reg"], tc_ot=c["exp_ot"],
                              pr_reg=p["reg_hours"] if p else None, pr_ot=p["ot_hours"] if p else None,
                              expected_pay=c["exp_pay"], payroll_pay=c["pr_pay"],
                              status="flagged" if found else "matches"))

    return dict(period=(start, end), employees=employees, issues=issues,
                journal_entry=build_entry(je, cfg["wages_payable_account"]), held=held, findings=findings)


# ---------- Outputs ----------
def write_outputs(result, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("employees", "issues", "journal_entry", "held", "findings"):
        pd.DataFrame(result[name]).to_csv(out / f"{name}.csv", index=False)
    emp, iss, je, held = (pd.DataFrame(result[k]) for k in ("employees", "issues", "journal_entry", "held"))
    md = lambda df: df.to_markdown(index=False, disable_numparse=True) if len(df) else "None."
    matched = emp[emp.status == "matches"]
    start, end = result["period"]
    amounts = [h["amount"] for h in result["held"]]
    held_total = sum((a for a in amounts if a is not None), ZERO)
    unpriced = sum(a is None for a in amounts)
    held_heading = f"## Held out (total {held_total}" + (
        f" + {unpriced} employee(s) with no rate to price them)" if unpriced else ")")
    lines = ["# Reconciliation report", "",
             f"Pay period {start} to {end}. Generated {datetime.now():%Y-%m-%d %H:%M}.", "",
             f"{len(matched)} of {len(emp)} employees match with no issues: {', '.join(matched.name) or 'none'}.", "",
             "## All employees", "", md(emp), "",
             "## Discrepancies", "", md(iss.drop(columns=["check"])) if len(iss) else "None.", "",
             "## What to check", "", md(iss[["emp_id", "issue", "check"]]) if len(iss) else "None.", "",
             "## Proposed journal entry", "", md(je), "",
             held_heading, "", md(held), "",
             "## All findings", "", md(pd.DataFrame(result["findings"])), ""]
    (out / "report.md").write_text("\n".join(lines))
    return out / "report.md"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Reconcile time-clock hours to payroll for one pay period.")
    parser.add_argument("--period", required=True, help="Pay period start date, YYYY-MM-DD (also the data folder name)")
    parser.add_argument("--config", default="config.json")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
        start = date.fromisoformat(args.period)
        result = reconcile(cfg, start, Path(cfg["data_dir"]) / args.period)
    except (ValueError, FileNotFoundError) as err:
        sys.exit(f"Error: {err}")
    print(write_outputs(result, Path(cfg["output_dir"]) / args.period).read_text())


if __name__ == "__main__":
    main()
