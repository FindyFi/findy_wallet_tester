"""Framework failures are labelled cells, but they are not interop findings.

A lost device session or a failed test setup says nothing about the wallet, so the header totals
and the history pass rate leave them out. The cell itself still renders, with its reason.
"""
import html
import json

import pytest

import generate_report as report

NODE = ("wallets/hovi/tests/test_credential_issuance.py::test_credential_issuance["
        "{agent}/credential_issuance-hovi]")
SETUP = "AssertionError: Active DID is '', expected 'JWK Identity' for did_method 'jwk'"
LOST = "RuntimeError: something about the session"


def _tid(agent):
    return NODE.format(agent=agent)


def _run(tmp_path, tests, categories=None):
    """tests: {agent: (result, headline)}; categories: {agent: category} written to summary.json."""
    wallet = tmp_path / "run" / "hovi"
    wallet.mkdir(parents=True)
    data = {_tid(a): [{"result": res, "log": f"E   {head}\n"}] for a, (res, head) in tests.items()}
    blob = html.escape(json.dumps({"tests": data}), quote=True)
    (wallet / "report.html").write_text(f'<div id="data-container" data-jsonblob="{blob}"></div>')
    if categories:
        rows = [{"nodeid": _tid(a), "outcome": "failed", "category": c}
                for a, c in categories.items()]
        (wallet / "summary.json").write_text(json.dumps({"tests": rows}))
    return wallet.parent


def test_each_fixture_id_parses():
    for agent in ("a_issuer", "b_issuer"):
        assert report.parse_test_id(_tid(agent))


def test_a_lost_session_is_counted_as_framework_not_failed(tmp_path):
    run = _run(tmp_path,
               {"a_issuer": ("Failed", LOST), "b_issuer": ("Failed", "RuntimeError: nope"),
                "c_issuer": ("Passed", "")},
               {"a_issuer": "lost_session", "b_issuer": "rejected"})
    totals = report.collect(run)["totals"]
    assert (totals["Framework"], totals["Failed"], totals["Passed"]) == (1, 1, 1)


def test_a_test_setup_failure_is_counted_as_framework_too(tmp_path):
    totals = report.collect(_run(tmp_path, {"a_issuer": ("Failed", SETUP)}))["totals"]
    assert (totals["Framework"], totals["Failed"]) == (1, 0)


def test_an_errored_lost_session_is_counted_as_framework_not_error(tmp_path):
    run = _run(tmp_path, {"a_issuer": ("Error", LOST)}, {"a_issuer": "lost_session"})
    totals = report.collect(run)["totals"]
    assert (totals["Framework"], totals["Error"]) == (1, 0)


def test_the_cell_is_still_shown_and_labelled(tmp_path):
    run = _run(tmp_path, {"a_issuer": ("Failed", LOST)}, {"a_issuer": "lost_session"})
    cell = report.collect(run)["issuance"]["hovi"]["a_issuer"]
    assert cell["reason"] == "lost_session"
    assert cell["outcome"] == "Failed"


@pytest.mark.parametrize("lost_first", [True, False])
def test_each_test_case_is_counted_by_its_own_reason_not_by_its_merged_cell(tmp_path, lost_first):
    """Two cases share one cell; the cell shows the higher-ranked rejection, but the lost session
    beside it is still the framework's, and the totals count test cases, not cells. Both read
    orders, because the merged cell keeps the rejection either way."""
    wallet = tmp_path / "run" / "hovi"
    wallet.mkdir(parents=True)
    ids = [NODE.format(agent="a_issuer"),
           NODE.format(agent="a_issuer").replace("credential_issuance-", "pension_issuance-")]
    rows = [{"nodeid": ids[0], "outcome": "failed", "category": "lost_session"},
            {"nodeid": ids[1], "outcome": "failed", "category": "rejected"}]
    if not lost_first:
        rows.reverse()
    data = {row["nodeid"]: [{"result": "Failed", "log": f"E   {LOST}\n"}] for row in rows}
    blob = html.escape(json.dumps({"tests": data}), quote=True)
    (wallet / "report.html").write_text(f'<div id="data-container" data-jsonblob="{blob}"></div>')
    (wallet / "summary.json").write_text(json.dumps({"tests": rows}))
    matrix = report.collect(wallet.parent)
    assert matrix["issuance"]["hovi"]["a_issuer"]["reason"] == "rejected"
    assert (matrix["totals"]["Framework"], matrix["totals"]["Failed"]) == (1, 1)


def test_a_failure_with_no_reason_still_counts_as_failed(tmp_path):
    run = _run(tmp_path, {"a_issuer": ("Failed", "RuntimeError: something odd")})
    totals = report.collect(run)["totals"]
    assert (totals["Failed"], totals["Framework"]) == (1, 0)


def test_the_history_pass_rate_leaves_framework_failures_out():
    now = {"run_ts": "2026-11-02_10-00-00", "totals": {"Passed": 1, "Failed": 1, "Framework": 2}}
    old = {"run_ts": "2026-11-01_10-00-00", "totals": {"Passed": 1, "Failed": 3}}
    out = report.render_run_table([old, now], now["run_ts"], {}, None)
    assert "50%" in out
    assert "25%" in out  # the old entry has no cells to recount, so it reads as stored


def _status(tmp_path, tests, categories=None):
    """The status band for the run, plus a second wallet that passes every row. Since iter-4.2
    a cell counts only where the matrix draws it, and a row is drawn only once it passes with
    some wallet, so the cells under test sit in drawn rows."""
    run = _run(tmp_path, tests, categories)
    other = run / "heidi"
    other.mkdir()
    data = {_tid(a).replace("hovi", "heidi"): [{"result": "Passed", "log": ""}] for a in tests}
    blob = html.escape(json.dumps({"tests": data}), quote=True)
    (other / "report.html").write_text(f'<div id="data-container" data-jsonblob="{blob}"></div>')
    matrix = report.collect(run)
    return report.render_status(matrix, report.visible_layout(matrix))


def test_the_status_band_names_the_uncounted_failures(tmp_path):
    out = _status(tmp_path,
                  {"a_issuer": ("Failed", LOST), "b_issuer": ("Failed", "RuntimeError: nope"),
                   "c_issuer": ("Passed", ""), "d_issuer": ("Failed", SETUP)},
                  {"a_issuer": "lost_session", "b_issuer": "rejected"})
    assert "2 not counted" in out
    assert 'title="Something on the testing side stopped these tests' in out


def test_without_uncounted_failures_the_status_band_is_unchanged(tmp_path):
    """Compared against the markup the redesign produced before the uncounted note existed."""
    out = _status(tmp_path, {"a_issuer": ("Failed", "RuntimeError: nope"),
                             "c_issuer": ("Passed", "")}, {"a_issuer": "rejected"})
    assert "not counted</span>" not in out and "uncounted" not in out
    assert ('<span class="figure">3 of 4</span>'
            '<span class="fig-text">test cases passed in this run (75%)</span></p>'
            '<p class="split">1 failed<span class="sep"> · </span>0 inconclusive</p>') in out


def test_the_status_figures_leave_the_uncounted_failures_out(tmp_path):
    out = _status(tmp_path, {"a_issuer": ("Failed", LOST), "c_issuer": ("Passed", "")},
                  {"a_issuer": "lost_session"})
    assert '<span class="figure">3 of 3</span>' in out and "passed in this run (100%)" in out
    assert "0 inconclusive" in out and "1 not counted" in out


def test_both_framework_descriptions_say_they_are_not_counted():
    for key in ("lost_session", "setup"):
        assert report.FAILURE_CATEGORIES[key]["description"].endswith(
            "It counts in no figure.")
