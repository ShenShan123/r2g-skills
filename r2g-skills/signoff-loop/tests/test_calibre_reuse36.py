"""Reject reports from failed Calibre attempts without running a second group."""
from types import SimpleNamespace

import pytest

import calibre_signoff as runner


@pytest.fixture
def simulated(tmp_path, monkeypatch):
    """A stub child can flush a valid summary before failing at shutdown."""
    gds = tmp_path / "6_final.gds"
    gds.write_bytes(b"layout")
    args = SimpleNamespace(gds=gds, odb=gds, work=tmp_path / "check", timeout=30, top="top")
    got = dict(calibre="stub", deck=gds, klayout="stub", cells=gds, openroad="stub")
    monkeypatch.setattr(runner, "apparatus", lambda kind: (got, []))
    monkeypatch.setattr(runner, "calibre_version", lambda exe: "simulated")
    monkeypatch.setattr(runner, "calibre_env", lambda: {})
    monkeypatch.setattr(runner, "prep_gds", lambda *args: {})
    monkeypatch.setattr(runner, "write_source", lambda *args: {})
    monkeypatch.setenv("R2G_CALIBRE_LICENCE_RETRIES", "1")
    monkeypatch.setenv("R2G_CALIBRE_LICENCE_WAIT_S", "0")
    monkeypatch.setenv("R2G_CALIBRE_MAX_JOBS", "0")
    monkeypatch.setenv("ASAP7_CALIBRE_DRC_RULECHECKS", "334")
    monkeypatch.setenv("R2G_CALIBRE_DRC_KEEP_GOING", "1")
    calls = []

    def check(*, exits, dirty=False, group_a_size=333, group_b_size=1, absent_on_retry=False, lvs=False):
        def run(cmd, cwd, log, timeout, env):
            group = "LVS" if "-lvs" in cmd else cwd.name.removeprefix("group_")
            calls.append(group)
            exit_code = exits[len(calls) - 1]
            if group == "LVS":
                log.write_text("LVS completed. CORRECT.\n")
                return exit_code
            report = cwd / "drc_report"
            log.write_text("Unable to obtain a license\n" if exit_code == 4 else "")
            if absent_on_retry and len(calls) > 1:
                return exit_code
            names = [runner.SLOW_CHECK] if group == "B" else [f"M1.S.{i}" for i in range(group_a_size)]
            count = group_b_size if group == "B" else group_a_size
            report.write_text("".join(
                f"RULECHECK {rule} ..... TOTAL Result Count = {int(dirty and rule == 'M1.S.0')}\n"
                for rule in names) + f"TOTAL DRC RuleChecks Executed: {count}\n")
            return exit_code

        monkeypatch.setattr(runner, "run", run)
        return (runner.do_lvs(args) if lvs else runner.do_drc(args)), calls

    return check


@pytest.mark.parametrize("rc,status", [(1, "failed"), (-9, "failed"), (124, "timeout")])
@pytest.mark.parametrize("group", ["A", "B"])
@pytest.mark.parametrize("dirty", [False, True])
def test_failed_drc_exit_overrides_a_complete_report(simulated, rc, status, group, dirty):
    result, calls = simulated(exits=[rc, 0] if group == "A" else [0, rc], dirty=dirty)
    assert calls == (["A"] if group == "A" else ["A", "B"])
    assert result["status"] == status and result["total_violations"] is None
    assert result["groups"][group]["complete"] is False
    assert result["groups"][group]["exit"] == rc


@pytest.mark.parametrize("rc,status", [(1, "error"), (-9, "error"), (124, "timeout")])
def test_failed_lvs_exit_overrides_correct_log(simulated, rc, status):
    result, calls = simulated(exits=[rc], lvs=True)
    assert calls == ["LVS"]
    assert result["status"] == status and result["verdict"] is result["match"] is None


def test_retried_checkout_cannot_reuse_failed_attempt_report(simulated):
    result, calls = simulated(exits=[4, 0, 0], absent_on_retry=True)
    assert calls == ["A", "A"]
    assert result["status"] == "failed" and not result["groups"]["A"]["complete"]


@pytest.mark.parametrize("bad_size", [1, 332, 334])
def test_bad_a_partition_skips_expensive_group(simulated, bad_size):
    result, calls = simulated(exits=[0, 0], group_a_size=bad_size)
    assert calls == ["A"]
    assert result["status"] == "failed" and "rule checks" in result["reason"]


def test_two_wrong_partition_sizes_cannot_sum_to_clean(simulated):
    result, calls = simulated(exits=[0, 0], group_a_size=332, group_b_size=2)
    assert calls == ["A"] and result["status"] == "failed"


def test_successful_retry_requires_fresh_report(simulated):
    result, calls = simulated(exits=[4, 0, 0])
    assert calls == ["A", "A", "B"]
    assert result["status"] == "clean" and result["rules_executed"] == 334


@pytest.mark.parametrize("rows", [
    "RULECHECK M1 ..... TOTAL Result Count = 0\n",
    "RULECHECK M1 ..... TOTAL Result Count = 0\n" * 2,
    "RULECHECK M1 ..... TOTAL Result Count = 1\nRULECHECK M1 ..... TOTAL Result Count = 0\n",
])
def test_partial_or_overwritten_counts_cannot_claim_clean(tmp_path, rows):
    (tmp_path / "drc_report").write_text(rows + "TOTAL DRC RuleChecks Executed: 2\n")
    assert runner.drc_counts(tmp_path) is None


def test_unselected_rules_are_not_executed_rules(tmp_path):
    (tmp_path / "drc_report").write_text(
        "RULECHECK M1 ..... TOTAL Result Count = 0\n"
        "RULECHECK ACTIVE.AUX.3 ..... NOT EXECUTED\n"
        "TOTAL DRC RuleChecks Executed: 1\n")
    assert runner.drc_counts(tmp_path) == ({"M1": 0}, 1)


@pytest.mark.parametrize("count, summary", [
    ("0", "1"), ("0", "invalid"), ("0 ?", "0"), ("0 (", "0"),
    ("0", "0\nTOTAL DRC Results Generated: 0")])
def test_inconsistent_summary_cannot_claim_clean(tmp_path, count, summary):
    (tmp_path / "drc_report").write_text(
        f"RULECHECK M1 ..... TOTAL Result Count = {count}\n"
        f"TOTAL DRC Results Generated: {summary}\nTOTAL DRC RuleChecks Executed: 1\n")
    assert runner.drc_counts(tmp_path) is None


def test_one_nonzero_counter_cannot_be_hidden(tmp_path):
    (tmp_path / "drc_report").write_text(
        "RULECHECK M1 ..... TOTAL Result Count = 1 (0)\nTOTAL DRC RuleChecks Executed: 1\n")
    assert runner.drc_counts(tmp_path) == ({"M1": 1}, 1)
