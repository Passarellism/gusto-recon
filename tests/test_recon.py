"""Each known trap in the data is a test. Targets come from docs/expected_results.md (worked by hand)."""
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
OT = CFG["overtime"]
TC_HEADER = "emp_id,name,location,week_start,total_hours,max_daily_hours\n"
PR_HEADER = "emp_id,name,state,dept,rate,reg_hours,ot_hours,status\n"


def run(data_dir=DATA):
    return recon.reconcile(CFG, PERIOD, data_dir)


def run_with(tmp_path, **files):
    """Copy the real data, replace or append to selected files, and run. files: name -> (mode, text)."""
    for f in DATA.iterdir():
        shutil.copy(f, tmp_path / f.name)
    for name, (mode, text) in files.items():
        path = tmp_path / CFG["file_names"][name]
        path.write_text(text if mode == "replace" else path.read_text().rstrip("\r\n") + "\n" + text)
    return run(tmp_path)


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
    assert recon.split_week(D(36), D("13.5"), "GA", OT)[:2] == (D(36), D(0))


def test_overlap_rule_counts_hours_once():
    # Assumption: CO week of 44 hrs with a 13.5-hr day -> 4 OT (max of daily 1.5, weekly 4), not 5.5.
    assert recon.split_week(D(44), D("13.5"), "CO", OT)[:2] == (D(40), D(4))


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
