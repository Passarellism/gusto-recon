"""Each known trap in the data is a test. Targets come from docs/expected_results.md (worked by hand)."""
import copy
import json
import shutil
import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import recon  # noqa: E402

PERIOD = date(2026, 10, 5)
DATA = ROOT / "data" / "2026-10-05"
CFG = json.loads((ROOT / "config.json").read_text())
RULES, _ = recon.state_rules(CFG)
TC_HEADER = "emp_id,name,location,week_start,total_hours,max_daily_hours\n"
PR_HEADER = "emp_id,name,state,dept,rate,reg_hours,ot_hours,status\n"


def run(data_dir=DATA, cfg=CFG):
    return recon.reconcile(cfg, PERIOD, data_dir)


def run_with(tmp_path, cfg=CFG, **files):
    """Copy the real data, replace or append to selected files, and run. files: name -> (mode, text)."""
    for f in DATA.iterdir():
        shutil.copy(f, tmp_path / f.name)
    for name, (mode, text) in files.items():
        path = tmp_path / CFG["file_names"][name]
        path.write_text(text if mode == "replace" else path.read_text().rstrip("\r\n") + "\n" + text)
    return run(tmp_path, cfg)


@pytest.fixture(scope="module")
def result():
    return run()


def emp(result, emp_id):
    return next(e for e in result["employees"] if e["emp_id"] == emp_id)


def issues(result, emp_id):
    return {i["issue"]: i for i in result["issues"] if i["emp_id"] == emp_id}


def held(result, emp_id):
    return [h["amount"] for h in result["held"] if h["emp_id"] == emp_id]


def checks(result):
    return {(f["emp_id"], f["check"]) for f in result["findings"]}


# --- Employees who are correct must not be flagged ---
@pytest.mark.parametrize("emp_id", ["E1002", "E1004"])
def test_correct_employees_not_flagged(result, emp_id):
    assert emp(result, emp_id)["status"] == "matches"
    assert issues(result, emp_id) == {}


def test_tom_weekly_ot(result):
    e = emp(result, "E1004")
    assert (e["tc_reg"], e["tc_ot"], e["expected_pay"]) == (D(75), D(1), D("1224.00"))


# --- Discrepancies in this period's data ---
def test_maya_weekly_ot_is_per_week_not_per_period(result):
    e = emp(result, "E1001")
    assert (e["tc_reg"], e["tc_ot"]) == (D(78), D(4))  # not 80 / 2
    i = issues(result, "E1001")["weekly_ot"]
    assert i["classification"] == recon.CONFIG and i["dollar_effect"] == D("44.00")


def test_priya_co_daily_ot_in_40_hour_week(result):
    e = emp(result, "E1003")
    assert (e["tc_reg"], e["tc_ot"]) == (D("74.5"), D("1.5"))
    i = issues(result, "E1003")["daily_ot"]
    assert i["classification"] == recon.PRODUCT and i["dollar_effect"] == D("16.13")
    assert "CO staff" in i["check"]  # state comes from data, not hard-coded


def test_rounding_is_half_up_not_bankers(result):
    # Priya: 1,650.125 must round to 1,650.13; Python's default (half-even) gives 1,650.12.
    assert emp(result, "E1003")["expected_pay"] == D("1650.13")


def test_keisha_lowercase_id_and_name_mismatch(result):
    i = issues(result, "E1005")
    assert set(i) == {"id_format", "name"}
    assert all(x["classification"] == recon.DATA and x["dollar_effect"] == 0 for x in i.values())


def test_luis_duplicate_counted_once(result):
    e = emp(result, "E1006")
    assert e["tc_reg"] + e["tc_ot"] == D(73)  # not 109
    assert set(issues(result, "E1006")) == {"duplicate"}


def test_dana_post_termination_hours_held(result):
    i = issues(result, "E1007")
    assert set(i) == {"post_term"}  # wk1 22 hrs matches payroll, so no hours issue
    assert i["post_term"]["classification"] == recon.DECISION
    assert held(result, "E1007") == [D("297.00")]


def test_sam_payroll_only_and_unmapped_dept_held(result):
    i = issues(result, "E1008")
    assert set(i) == {"payroll_only", "unmapped_dept"}
    assert i["payroll_only"]["dollar_effect"] == D("-1440.00")
    assert held(result, "E1008") == [D("1440.00")]


# --- Journal entry ---
def test_journal_entry(result):
    je = {e["account"]: (e["debit"], e["credit"]) for e in result["journal_entry"]}
    assert je == {"6110": (D("3498.13"), 0), "6120": (D("1293.00"), 0), "6210": (D("2684.00"), 0),
                  "6220": (D("798.00"), 0), "2100": (0, D("8273.13"))}
    assert sum(h["amount"] for h in result["held"]) == D("1737.00")


def test_tie_out_to_register(result):
    register = sum(e["payroll_pay"] for e in result["employees"])
    posted = sum(e["debit"] for e in result["journal_entry"])
    assert register == D("9653.00")
    assert register + D("44.00") + D("16.13") + D("297.00") == posted + sum(h["amount"] for h in result["held"])


# --- OT rules on synthetic weeks ---
def test_georgia_has_no_daily_ot():
    assert recon.split_week(D(36), D("13.5"), RULES["GA"])[:2] == (D(36), D(0))


def test_overlap_rule_counts_hours_once():
    # CO week of 44 hrs with a 13.5-hr day -> 4 OT (max of daily 1.5, weekly 4), not 5.5.
    # The larger payment applies (Colorado COMPS Order Rule 4.1.2).
    assert recon.split_week(D(44), D("13.5"), RULES["CO"])[:2] == (D(40), D(4))


def test_mixed_ot_causes_split(tmp_path):
    # CO, $20/hr: wk1 40 hrs with a 13-hr day (1 daily OT), wk2 44 hrs (4 weekly OT). Payroll paid all 84 as regular.
    # Each OT hour moved from regular adds $20 x 0.5 = $10: weekly 4 x $10 = $40 (setup), daily 1 x $10 = $10 (sync gap).
    r = run_with(tmp_path,
                 time_clock=("append", "E2001,Ana Cruz,DEN,2026-10-05,40,13\nE2001,Ana Cruz,DEN,2026-10-12,44,9\n"),
                 payroll=("append", "E2001,Ana Cruz,CO,Kitchen,20,84,0,Active\n"))
    i = issues(r, "E2001")
    assert set(i) == {"weekly_ot", "daily_ot"}
    assert (i["weekly_ot"]["dollar_effect"], i["daily_ot"]["dollar_effect"]) == (D("40.00"), D("10.00"))
    assert i["weekly_ot"]["classification"] == recon.CONFIG and i["daily_ot"]["classification"] == recon.PRODUCT
    e = emp(r, "E2001")
    assert e["expected_pay"] - e["payroll_pay"] == D("50.00")  # the two parts add up to the full gap


def test_overlap_week_is_weekly_not_daily(tmp_path):
    # CO 44-hr week with a 13.5-hr day: weekly OT (4) already covers daily (1.5), so it's a setup issue only.
    r = run_with(tmp_path,
                 time_clock=("append", "E2005,Eli Fox,DEN,2026-10-05,44,13.5\nE2005,Eli Fox,DEN,2026-10-12,40,8\n"),
                 payroll=("append", "E2005,Eli Fox,CO,Kitchen,20,84,0,Active\n"))
    assert set(issues(r, "E2005")) == {"weekly_ot"}
    assert issues(r, "E2005")["weekly_ot"]["dollar_effect"] == D("40.00")


def test_ot_overpaid_wording(tmp_path):
    # GA, $15/hr, 38 + 38 hrs: no OT due, but payroll paid 72 reg + 4 OT. 4 x $15 x 0.5 = $30 overpaid.
    r = run_with(tmp_path,
                 time_clock=("append", "E2006,Flo Day,ATL,2026-10-05,38,8\nE2006,Flo Day,ATL,2026-10-12,38,8\n"),
                 payroll=("append", "E2006,Flo Day,GA,Kitchen,15,72,4,Active\n"))
    i = issues(r, "E2006")
    assert set(i) == {"ot_overpaid"}
    assert i["ot_overpaid"]["dollar_effect"] == D("-30.00")
    assert "paid as regular" not in i["ot_overpaid"]["reasoning"]


def test_split_at_termination_without_files():
    # Job 4 on its own: Dana-style weeks, terminated mid-period. No CSVs needed.
    weeks = [dict(week_start=date(2026, 10, 5), total_hours=D(22), max_daily_hours=D(8)),
             dict(week_start=date(2026, 10, 12), total_hours=D(18), max_daily_hours=D(8))]
    p = dict(rate=D("16.5"), reg_hours=D(22), ot_hours=D(0), term_date=date(2026, 10, 9))
    c = recon.compute_pay(weeks, p, RULES["CO"], lambda x: x.quantize(recon.CENT))
    assert (c["pre_reg"], c["post_hours"], c["pre_pay"], c["exp_pay"] - c["pre_pay"]) == (D(22), D(18), D("363.00"), D("297.00"))


# --- Paths this period's data doesn't hit ---
def test_clock_only_employee_held(tmp_path):
    r = run_with(tmp_path, time_clock=("append", "E1009,New Hire,DEN,2026-10-05,20,8\n"))
    assert set(issues(r, "E1009")) == {"clock_only"}
    assert issues(r, "E1009")["clock_only"]["classification"] == recon.DECISION
    assert held(r, "E1009") == [None]  # no rate, so no amount
    assert sum(e["credit"] for e in r["journal_entry"]) == D("8273.13")  # rest of the entry unchanged


def test_conflicting_rows_held(tmp_path):
    r = run_with(tmp_path, time_clock=("append", "E1002,Jonas Reyes,DEN,2026-10-05,35,8\n"))
    assert "conflict" in issues(r, "E1002")
    assert held(r, "E1002") == [D("930.00")]  # payroll's figure; time clock is ambiguous


def test_payroll_duplicate_held(tmp_path):
    r = run_with(tmp_path, payroll=("append", "E1002,Jonas Reyes,CO,FOH,15,62,0,Active\n"))
    i = issues(r, "E1002")["payroll_duplicate"]
    assert i["classification"] == recon.DATA and "2 times" in i["reasoning"]
    assert held(r, "E1002") == [D("930.00")]


def test_location_state_mismatch_held(tmp_path):
    tc = (DATA / "time_clock.csv").read_text().replace("E1002,Jonas Reyes,DEN", "E1002,Jonas Reyes,ATL")
    r = run_with(tmp_path, time_clock=("replace", tc))
    assert "location" in issues(r, "E1002")
    assert held(r, "E1002") == [D("930.00")]


# --- Validation ---
def test_missing_file_clear_error(tmp_path):
    with pytest.raises(ValueError, match="time_clock: file not found"):
        run(tmp_path)


def test_empty_file_clear_error(tmp_path):
    with pytest.raises(ValueError, match="payroll: file is empty"):
        run_with(tmp_path, payroll=("replace", ""))


def test_missing_column_fails_loudly(tmp_path):
    with pytest.raises(ValueError, match="max_daily_hours"):
        run_with(tmp_path, time_clock=("replace", "emp_id,name,location,week_start,total_hours\nE1,A,DEN,2026-10-05,40\n"))


def test_extra_column_reported(tmp_path):
    tc = (DATA / "time_clock.csv").read_text().splitlines()
    tc = [tc[0] + ",notes"] + [line + "," for line in tc[1:]]
    r = run_with(tmp_path, time_clock=("replace", "\n".join(tc)))
    assert ("", "extra_column") in checks(r)
    assert sum(e["credit"] for e in r["journal_entry"]) == D("8273.13")  # extra column changes nothing else


def test_bad_rows_excluded_and_reported(tmp_path):
    r = run_with(tmp_path, time_clock=("append",
                 "E1009,X,NYC,2026-10-05,40,8\n"      # location not allowed
                 "E1010,Y,DEN,2026-10-19,40,8\n"      # outside pay period
                 "E1011,Z,DEN,2026-10-05,60,5\n"      # 60 hrs with max 5/day is impossible
                 "E1012,W,DEN,2026-10-05,-4,8\n"))    # negative
    assert {("E1009", "not_allowed"), ("E1010", "invalid_row"), ("E1011", "invalid_row")} <= checks(r)
    assert any(f["emp_id"] == "E1012" and "is negative" in f["detail"] for f in r["findings"])

@pytest.mark.parametrize("bad", ["nan", "NaN", "inf", "-Infinity", "sNaN"])
def test_non_finite_numbers_rejected(tmp_path, bad):
    r = run_with(
        tmp_path,
        time_clock=("append", f"E1013,V,DEN,2026-10-05,{bad},8\n"),          # bad hours
        payroll=("append", f"E1014,U,CO,Kitchen,{bad},80,0,Active\n"),  # bad rate
    )
    assert {("E1013", "invalid_value"), ("E1014", "invalid_value")} <= checks(r)
    assert not {"E1013", "E1014"} & {e["emp_id"] for e in r["employees"]}  # excluded, run didn't crash


def test_blank_id_rejected(tmp_path):
    r = run_with(tmp_path, time_clock=("append", ",No Id,DEN,2026-10-05,10,8\n,Also None,DEN,2026-10-05,12,8\n"))
    assert "" not in {e["emp_id"] for e in r["employees"]}  # not merged into one made-up employee
    assert sum(f["check"] == "invalid_value" and f["emp_id"] == "" for f in r["findings"]) == 2


def test_payroll_id_format_names_payroll(tmp_path):
    pr = (DATA / "payroll_register.csv").read_text().replace("E1002,", "e1002,")
    r = run_with(tmp_path, payroll=("replace", pr))
    i = issues(r, "E1002")["id_format"]
    assert i["reasoning"].startswith("Payroll ID 'e1002'") and "payroll" in i["check"]


# --- GL mapping ---
def test_gl_duplicate_same_account_noted(tmp_path):
    r = run_with(tmp_path, gl_mapping=("append", "DEN,Kitchen,6110\n"))
    assert ("", "duplicate") in checks(r)
    assert sum(e["credit"] for e in r["journal_entry"]) == D("8273.13")  # nothing else changes


def test_gl_conflict_held_not_guessed(tmp_path):
    # DEN FOH mapped to two accounts: Jonas ($930.00, otherwise clean) is held, not posted to a guess.
    r = run_with(tmp_path, gl_mapping=("append", "DEN,FOH,6199\n"))
    assert set(issues(r, "E1002")) == {"gl_conflict"}
    assert held(r, "E1002") == [D("930.00")]
    assert "6199" not in {e["account"] for e in r["journal_entry"]}


# --- State rules live in one place ---
def test_adding_a_state_in_one_place(tmp_path):
    # Add TX to the states block only. A TX employee must appear (held for the missing GL account), not vanish.
    cfg = copy.deepcopy(CFG)
    cfg["states"]["TX"] = dict(locations=["DAL"], weekly_ot_hours=40, daily_ot_hours=None, ot_multiplier="1.5")
    r = run_with(tmp_path, cfg,
                 time_clock=("append", "E2004,Di Lee,DAL,2026-10-05,30,8\n"),
                 payroll=("append", "E2004,Di Lee,TX,Kitchen,15,30,0,Active\n"))
    assert "E2004" in {e["emp_id"] for e in r["employees"]}
    assert set(issues(r, "E2004")) == {"unmapped_dept"}


def test_two_locations_in_one_state(tmp_path):
    # A second Colorado restaurant (BOU) with its own GL account posts there.
    cfg = copy.deepcopy(CFG)
    cfg["states"]["CO"]["locations"].append("BOU")
    r = run_with(tmp_path, cfg,
                 time_clock=("append", "E2007,Gus Ng,BOU,2026-10-05,30,8\n"),
                 payroll=("append", "E2007,Gus Ng,CO,Kitchen,20,30,0,Active\n"),
                 gl_mapping=("append", "BOU,Kitchen,6130\n"))
    assert issues(r, "E2007") == {}
    assert {e["account"]: e["debit"] for e in r["journal_entry"]}["6130"] == D("600.00")


def test_ot_multiplier_per_state(tmp_path):
    # A state with double-time OT: 44 hrs at $15 = 40 x 15 + 4 x 15 x 2 = $720.00.
    cfg = copy.deepcopy(CFG)
    cfg["states"]["GA"]["ot_multiplier"] = "2"
    r = run_with(tmp_path, cfg,
                 time_clock=("append", "E2008,Hal Om,ATL,2026-10-05,44,9\n"),
                 payroll=("append", "E2008,Hal Om,GA,Kitchen,15,40,4,Active\n"))
    assert emp(r, "E2008")["expected_pay"] == D("720.00") and issues(r, "E2008") == {}


# --- Config ---
def test_config_missing_setting_clear_error(tmp_path):
    cfg = copy.deepcopy(CFG)
    del cfg["wages_payable_account"]
    with pytest.raises(ValueError, match="missing setting.*wages_payable_account"):
        run(DATA, cfg)


def test_config_location_in_two_states(tmp_path):
    cfg = copy.deepcopy(CFG)
    cfg["states"]["GA"]["locations"].append("DEN")
    with pytest.raises(ValueError, match="DEN is listed under both CO and GA"):
        run(DATA, cfg)


def test_zero_rate_rejected(tmp_path):
    r = run_with(tmp_path, payroll=("append", "E1009,A,CO,FOH,0,10,0,Active\n"))
    assert any(f["emp_id"] == "E1009" and "zero or negative" in f["detail"] for f in r["findings"])


@pytest.mark.parametrize("status", ["Terminated", "Active 2026-10-09", "Inactive", "Terminated 2026-13-40"])
def test_bad_status_rejected(tmp_path, status):
    r = run_with(tmp_path, payroll=("append", f"E1009,A,CO,FOH,15,10,0,{status}\n"))
    assert ("E1009", "invalid_value") in checks(r)
    assert "E1009" not in {e["emp_id"] for e in r["employees"]}


# --- Command line ---
def test_cli_writes_period_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shutil.copytree(DATA, tmp_path / "data" / "2026-10-05")
    shutil.copy(ROOT / "config.json", tmp_path / "config.json")
    recon.main(["--period", "2026-10-05"])
    out = tmp_path / "output" / "2026-10-05"
    assert {p.name for p in out.iterdir()} == {"employees.csv", "issues.csv", "journal_entry.csv", "held.csv",
                                               "findings.csv", "report.md"}
    assert "Pay period 2026-10-05 to 2026-10-18. Generated" in (out / "report.md").read_text()


def test_cli_missing_period_folder_exits_cleanly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shutil.copy(ROOT / "config.json", tmp_path / "config.json")
    with pytest.raises(SystemExit, match="Error: time_clock: file not found"):
        recon.main(["--period", "2026-10-19"])


def test_cli_config_typo_exits_cleanly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = copy.deepcopy(CFG)
    cfg["wages_payble_account"] = cfg.pop("wages_payable_account")  # typo
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(SystemExit, match="Error: config.json is missing setting"):
        recon.main(["--period", "2026-10-05"])


def test_held_heading_counts_unpriced_employees(tmp_path):
    # A clock-only employee is held with no amount; the heading must say so rather than look complete.
    r = run_with(tmp_path, time_clock=("append", "E1009,New Hire,DEN,2026-10-05,20,8\n"))
    report = recon.write_outputs(r, tmp_path / "out").read_text()
    assert "## Held out (total 1737.00 + 1 employee(s) with no rate to price them)" in report
