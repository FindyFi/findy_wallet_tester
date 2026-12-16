"""The report's figures and lists (report redesign iteration 3).

- Hiding is decided over the whole run, never per collection (user rule 2026-11-26).
- Every figure counts all test cases, and each collection says how many are left out.
- The history recounts old runs from their stored cells, so its two tables agree.
- The "Passed tests" section is gone; the devices note and the changelog table (iteration 4.5).
"""

import json
from datetime import datetime
import re
from pathlib import Path

import pytest

import generate_report as report
from generate_report import (COLLECTION_TAGS, collection_tallies, devices_note,
                                     display_name, render_html, render_key, render_results,
                                     render_run_table, render_status, row_label, run_tally,
                                     shown_cells, shown_wallets, visible_layout)

REGISTRY = Path(__file__).resolve().parents[2] / "config" / "providers.json"


def _cell(outcome, reason=None, **extra):
    return {"outcome": outcome, "reason": reason, **extra}


def _matrix(issuance, verification=None, groups=None, types=None, info=None):
    """A matrix in collect()'s shape, from {wallet: {agent: cell}} per flow."""
    verification = verification or {}
    wallets = list(dict.fromkeys(list(issuance) + list(verification)))
    return {
        "run_ts": "2026-11-25_14-39-13",
        "wallets": wallets,
        "columns": [{"key": w, "wallet": w, "variant": None, "label": w.title(),
                     "no_report": False} for w in wallets],
        "issuance_agents": sorted({a for cells in issuance.values() for a in cells}),
        "verification_agents": sorted({a for cells in verification.values() for a in cells}),
        "issuance": issuance,
        "verification": verification,
        "agent_groups": groups or {},
        "agent_types": types or {},
        "wallet_info": info or {},
    }


def _rows(collection):
    return [agent for block in collection["blocks"] for _, agent in block["rows"]]


# --- whole-run hiding -----------------------------------------------------------------------------

def test_a_wallet_with_no_pass_anywhere_in_the_run_is_hidden_everywhere():
    groups = {"a_issuer": "A", "b_issuer": "B"}
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")},
                 "ghost": {"a_issuer": _cell("Failed", "rejected"), "b_issuer": _cell("Error")}},
                groups=groups)
    assert shown_wallets(m) == ["heidi"]
    assert [c["columns"] for c in visible_layout(m)] == [["heidi"], ["heidi"]]


def test_a_wallet_that_passed_in_one_collection_has_ordinary_cells_in_the_others():
    # Gataca in this run: passes in Pension demo only, failed cells in FIDES drawn as failed.
    groups = {"a_issuer": "A", "b_issuer": "B"}
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")},
                 "gataca": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed", "rejected")}},
                groups=groups)
    layout = visible_layout(m)
    html = render_results(m, layout, shown_cells(layout), Path("."), False)
    assert "void" not in html and "Not shown" not in html and "Left out" not in html
    # Both collections draw both columns: two cells per row.
    assert html.count('class="cell s-pass"') == 3 and html.count('class="cell s-fail"') == 1


def test_an_issuer_with_no_pass_with_any_wallet_is_hidden_and_counts_nowhere():
    m = _matrix({"heidi": {"good_issuer": _cell("Passed"), "bad_issuer": _cell("Failed")},
                 "hovi": {"good_issuer": _cell("Failed"), "bad_issuer": _cell("Failed")}})
    [coll] = visible_layout(m)
    assert _rows(coll) == ["good_issuer"]
    # Hovi has no pass either: only good_issuer x heidi is drawn, and only it counts.
    assert (coll["passed"], coll["total"]) == (1, 1)


def test_rendering_keeps_every_cell_in_the_data(tmp_path):
    m = _matrix({"heidi": {"good_issuer": _cell("Passed"), "bad_issuer": _cell("Failed")},
                 "ghost": {"good_issuer": _cell("Failed"), "bad_issuer": _cell("Error")}})
    before = json.dumps(m, sort_keys=True)
    page = render_html(m, tmp_path, False)
    assert json.dumps(m, sort_keys=True) == before
    # The page names neither the hidden wallet nor the hidden row.
    assert "Ghost" not in page and "Bad" not in page


# --- "left out" counts ----------------------------------------------------------------------------

def _run_like():
    """Two collections: hidden rows, a hidden column, a framework failure in a drawn cell."""
    groups = {"p_issuer": "Pension demo", "q_issuer": "Pension demo", "x_issuer": "FIDES Community",
              "y_issuer": "FIDES Community"}
    return _matrix({
        "heidi": {"p_issuer": _cell("Passed"), "q_issuer": _cell("Failed", "rejected"),
                  "x_issuer": _cell("Passed"), "y_issuer": _cell("Failed", "rejected")},
        "gataca": {"p_issuer": _cell("Passed"), "q_issuer": _cell("Failed", "rejected"),
                   "x_issuer": _cell("Error", "setup"), "y_issuer": _cell("Failed")},
        "ghost": {"p_issuer": _cell("Failed"), "q_issuer": _cell("Failed"),
                  "x_issuer": _cell("Failed", "processing"), "y_issuer": _cell("Failed")},
    }, groups=groups)


def test_a_collection_counts_only_the_cells_its_matrix_draws():
    pension, fides = visible_layout(_run_like())
    # Pension: row p with heidi and gataca (q passed nothing, ghost passed nothing): 2/2.
    assert (pension["passed"], pension["total"], pension["uncounted"]) == (2, 2, 0)
    # FIDES: row x with heidi (pass) and gataca (setup: drawn, not counted): 1/1.
    assert (fides["passed"], fides["total"], fides["uncounted"]) == (1, 1, 1)
    assert "left_out" not in pension


def test_the_bands_carry_no_left_out_count_and_name_the_drawn_testing_side_stops():
    m = _run_like()
    layout = visible_layout(m)
    html = render_results(m, layout, shown_cells(layout), Path("."), False)
    assert "left out" not in html
    assert re.search(r'<span class="cb-note" title="Something on the testing side[^"]*">'
                     r'· 1 not counted</span>', html)


def test_a_collection_with_nothing_left_out_has_no_clause():
    m = _matrix({"heidi": {"a_issuer": _cell("Passed")}})
    layout = visible_layout(m)
    assert "left out" not in render_results(m, layout, shown_cells(layout), Path("."), False)


def test_the_status_band_states_that_every_figure_is_the_matrix():
    m = _run_like()
    out = render_status(m, visible_layout(m))
    assert f'<p class="cl-note">{report.OVERVIEW_NOTE}</p>' in out
    assert report.OVERVIEW_NOTE == (
        "Every figure counts only the test cases shown in the matrix. Wallets, issuers and "
        "verifiers that passed nothing in this run are left out and not counted, and so is a "
        "test stopped by the testing side.")
    assert "1 not counted" in out  # FIDES x gataca, drawn


def test_a_testing_side_stop_in_a_left_out_row_is_mentioned_nowhere():
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Error", "setup")}})
    layout = visible_layout(m)
    assert "not counted</span>" not in render_status(m, layout)
    assert all(coll["uncounted"] == 0 for coll in layout)


def test_a_hidden_collection_counts_nothing():
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed")}},
                groups={"a_issuer": "A", "b_issuer": "B"})
    a, b = visible_layout(m)
    assert (a["total"], b["blocks"], b["total"]) == (1, [], 0)


def test_a_drawn_framework_failure_has_its_own_glyph_and_key_item():
    m = _run_like()
    layout = visible_layout(m)
    shown = shown_cells(layout)
    html = render_results(m, layout, shown, Path("."), False)
    assert 'class="cell s-uncounted"' in html and 'aria-label="Not counted"' in html
    assert ("<strong>Not counted</strong> — something on the testing side stopped the test, "
            "not the wallet. It counts in no figure.") in render_key(m, shown)
    clean = _matrix({"heidi": {"a_issuer": _cell("Passed")}})
    assert "Not counted" not in render_key(clean, shown_cells(visible_layout(clean)))


# --- the history recount --------------------------------------------------------------------------

def _entry(ts, cells, totals):
    return {"run_ts": ts, "totals": totals, "cells": {"issuance": {"heidi": cells}},
            "wallets": {}, "no_report": []}


def test_an_old_run_is_recounted_under_its_own_hiding_and_leaves_harness_failures_out():
    old = {"run_ts": "2026-09-24_14-00-53", "totals": {"Passed": 4, "Failed": 3},
           "cells": {"issuance": {
               "heidi": {"a_issuer": "Passed", "b_issuer": "Failed:harness",
                         "c_issuer": "Failed:rejected"},
               "hovi": {"a_issuer": "Passed", "b_issuer": "Passed", "c_issuer": "Passed"},
               "ghost": {"a_issuer": "Failed:rejected", "b_issuer": "Error"}}}}
    # ghost passed nothing that night: its column counts nowhere. b x heidi is a harness stop.
    assert run_tally(old) == (4, 5)


def test_a_run_with_no_cells_reads_as_stored():
    assert run_tally({"totals": {"Passed": 1, "Failed": 3, "Error": 1}}) == (1, 5)


def test_the_run_table_counts_the_same_cells_as_the_collection_tallies():
    groups = {"a_issuer": "A", "b_issuer": "B"}
    old = _entry("2026-09-24_14-00-53", {"a_issuer": "Failed:harness", "b_issuer": "Passed"},
                 {"Passed": 1, "Failed": 1})
    now = _entry("2026-11-25_14-39-13", {"a_issuer": "Passed", "b_issuer": "Passed"},
                 {"Passed": 2, "Failed": 0})
    tallies = collection_tallies(old, groups)
    assert tuple(map(sum, zip(*tallies.values()))) == run_tally(old) == (1, 1)
    out = render_run_table([old, now], now["run_ts"], groups, None)
    assert '<span class="frac">1/1</span>' in out and '<span class="frac">1/2</span>' not in out


# --- registry names --------------------------------------------------------------------------

def _registry_rows():
    data = json.loads(REGISTRY.read_text())
    return {role: [f"{key}_{suffix}" for key in data.get(section) or {}]
            for section, suffix, role in (("issuers", "issuer", "issuers"),
                                          ("verifiers", "verifier", "verifiers"))}


@pytest.mark.parametrize("role", ["issuers", "verifiers"])
def test_every_registry_name_is_unique_within_its_role(role):
    labels = [row_label(row) for row in _registry_rows()[role]]
    assert len(labels) == len(set(labels))


@pytest.mark.parametrize("row", [r for rows in _registry_rows().values() for r in rows])
def test_every_registry_name_is_short_enough_to_fit_beside_its_tag(row):
    assert len(row_label(row)) <= 36


def test_age_verification_is_spelled_av():
    assert display_name("igrant_playground_av_mdoc") == "iGrant Playground AV mDoc"


def test_collections_have_short_tags_for_the_dropped_out_names():
    assert COLLECTION_TAGS == {"FIDES Community": "FIDES", "EUDI credentials": "EUDI"}


def _lists_matrix():
    groups = {"verana_issuer": "FIDES Community", "authbound_issuer": "Pension demo",
              "zeta_issuer": "Pension demo"}
    types = {"verana_issuer": {"name": "Verandia Citizen ID as SD-JWT", "format": "dc+sd-jwt",
                               "vct": "v"}}
    info = {w: {"device_name": "sdk_gphone64_arm64", "platform": "Android",
                "platform_version": "13", "version_name": "1.0", "package": f"org.{w}"}
            for w in ("toppan", "heidi")}
    return _matrix({"toppan": {"verana_issuer": _cell("Passed"), "authbound_issuer": _cell("Passed"),
                               "zeta_issuer": _cell("Passed")},
                    "heidi": {"verana_issuer": _cell("Failed"), "authbound_issuer": _cell("Failed"),
                              "zeta_issuer": _cell("Passed")}},
                   groups=groups, types=types, info=info)


def test_the_devices_note_states_the_shared_device_once():
    m = _lists_matrix()
    earlier = {"run_ts": "2026-09-24_14-00-53", "wallets": {
        "toppan": {"device_name": "moto g24", "platform_version": "14"},
        "heidi": {"device_name": "sdk_gphone64_arm64", "platform": "Android",
                  "platform_version": "13"}}}
    assert devices_note(m, ["heidi", "toppan"], earlier) == (
        "Every wallet shown ran on the same device: Emulator · Android 13. In the run of "
        "24 Sep 2026, 1/2 of them ran on Phone (moto g24) · Android 14.")
    assert devices_note(m, ["heidi", "toppan"], None) == \
        "Every wallet shown ran on the same device: Emulator · Android 13."
    assert devices_note(m, [], None) == "" and devices_note(m, ["nobody"], None) == ""


def test_several_devices_read_one_sentence_each_largest_group_first():
    m = _lists_matrix()
    info = m["wallet_info"]
    info["gataca"] = dict(info["heidi"])
    info["paradym"] = dict(info["heidi"])
    info["hovi"] = {"device_name": "moto g24", "platform": "Android", "platform_version": "14"}
    earlier = {"run_ts": "2026-09-24_14-00-53", "wallets": {}}
    assert devices_note(m, ["toppan", "hovi", "heidi", "paradym", "gataca"], earlier) == (
        "Gataca, Heidi, Paradym and Toppan ran on Emulator · Android 13. "
        "Hovi ran on Phone (moto g24) · Android 14.")
    assert devices_note(m, ["hovi", "heidi"], None) == (
        "Heidi ran on Emulator · Android 13. Hovi ran on Phone (moto g24) · Android 14.")


def test_the_devices_note_sits_under_the_matrix_in_the_detailed_view_and_passed_tests_is_gone():
    m = _lists_matrix()
    layout = visible_layout(m)
    out = render_results(m, layout, shown_cells(layout), Path("."), False, [])
    assert out.index("</table>") < out.index('class="caption devices-note detail-only"')
    page = render_html(m, Path("."), False)
    assert 'id="passed"' not in page and "Passed tests" not in page and 'class="pt' not in page
    assert "#passed" not in page and "table.pt" not in page


def test_collections_follow_registry_order_not_the_alphabet():
    groups = {"p_issuer": "Pension demo", "f_issuer": "FIDES Community"}
    m = _matrix({"heidi": {"p_issuer": _cell("Passed"), "f_issuer": _cell("Passed")}},
                groups=groups)
    assert [c["name"] for c in visible_layout(m)] == ["Pension demo", "FIDES Community"]


def test_without_a_registry_every_row_falls_under_other():
    m = _matrix({"heidi": {"a_issuer": _cell("Passed")}})
    assert [c["name"] for c in visible_layout(m)] == ["Other"]


def test_an_issuance_only_run_has_no_verifiers_block():
    m = _matrix({"heidi": {"a_issuer": _cell("Passed")}}, groups={"a_issuer": "A"})
    [coll] = visible_layout(m)
    assert [b["title"] for b in coll["blocks"]] == ["Issuers"]


# --- review-iter-2 #14 ----------------------------------------------------------------------------

def test_a_reason_change_with_no_earlier_reason_does_not_claim_a_change():
    out = report._outcome_td(_cell("Failed", "rejected", change="reason", previous_reason=None),
                             "2026-09-24_14-00-53")
    assert "no reason was recorded then." in out and "the reason changed" not in out
    out = report._outcome_td(_cell("Failed", "rejected", change="reason",
                                   previous_reason="processing"), "2026-09-24_14-00-53")
    assert "the reason changed (was: Timed out)." in out


# --- the overview reads count first (user rule 2026-11-26, during iter-3) ----------------------------

def test_the_overview_reads_count_first_and_keeps_the_not_counted_note():
    m = _run_like()
    out = render_status(m, visible_layout(m))
    assert '<span class="figure">3 of 3</span>' in out
    assert "test cases passed in this run (100%)" in out
    assert '<span class="cl-stat">2 of 2 passed (100%)</span></span>' in out
    assert re.search(r'<span class="cl-stat">1 of 1 passed \(100%\)</span>'
                     r'<span class="cl-left" title="[^"]+">· 1 not counted</span>', out)
    assert "left out</span>" not in out
    # Every other figure stays percent first.
    layout = visible_layout(m)
    assert '<span class="pct">100%</span> <span class="frac">2/2</span></span> passed' in \
        render_results(m, layout, shown_cells(layout), Path("."), False)


# --- History compares like with like (review-iter-3 #2) ------------------------------------------

def test_a_pair_stopped_by_the_testing_side_then_is_not_compared():
    # heidi passes every row, so gataca's cells are drawn today.
    m = _matrix({"gataca": {"a_issuer": _cell("Failed", "rejected"), "b_issuer": _cell("Passed"),
                            "c_issuer": _cell("Passed"), "d_issuer": _cell("Failed", "setup")},
                 "heidi": {a: _cell("Passed") for a in ("a_issuer", "b_issuer", "c_issuer",
                                                        "d_issuer")}})
    previous = {"run_ts": "2026-09-24_14-00-53", "cells": {"issuance": {"gataca": {
        "a_issuer": "Failed:harness", "b_issuer": "Passed", "c_issuer": "Failed:rejected",
        "d_issuer": "Passed"}}}}
    report.annotate_changes(m, previous)
    out = report._change_sentences(m)
    # b and c were counted then; a was stopped then; d is not counted now, so in no line;
    # heidi did not run then: 4 new. 2 + 4 + 1 = 7 = the headline.
    assert ("<strong>In both runs:</strong> 2 test cases. Passed now "
            '<span class="stat"><span class="pct">100%</span> <span class="frac">2/2</span></span>, '
            'then <span class="stat"><span class="pct">50%</span> <span class="frac">1/2</span>'
            "</span>.") in out
    assert "<strong>New in this run:</strong> 4 test cases." in out
    assert ('<p class="caption">1 more test case ran in both runs, but the run of 24 Sep 2026 '
            "counted it in no figure.</p>") in out
    assert report.state_counts(m)["pass"] + report.state_counts(m)["fail"] == 7
    assert m["issuance"]["gataca"]["a_issuer"]["previous_uncounted"] is True


def test_in_both_runs_compares_a_pair_that_the_earlier_report_left_out():
    # Then, a_issuer passed with nobody: that run's report left its row out. Its result then
    # (Failed) is still a fact, and today it passes: it is compared, and it started passing.
    m = _matrix({"gataca": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")}})
    previous = {"run_ts": "2026-09-24_14-00-53", "cells": {"issuance": {"gataca": {
        "a_issuer": "Failed:rejected", "b_issuer": "Passed"}}}}
    report.annotate_changes(m, previous)
    out = report._change_sentences(m)
    assert "<strong>In both runs:</strong> 2 test cases." in out
    assert 'then <span class="stat"><span class="pct">50%</span> <span class="frac">1/2</span>' in out
    assert m["issuance"]["gataca"]["a_issuer"]["change"] == "fixed"
    # A pair hidden today is not compared: it is not in today's report.
    m2 = _matrix({"gataca": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed")}})
    report.annotate_changes(m2, previous)
    assert "<strong>In both runs:</strong> 1 test case." in report._change_sentences(m2)



# --- iter-4.2: one shared check, in_report() ------------------------------------------------------

def test_in_report_counts_a_cell_only_if_it_is_drawn_and_counted():
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed"),
                           "c_issuer": _cell("Error", "setup"), "d_issuer": _cell("Skipped")},
                 "hovi": {"a_issuer": _cell("Failed"), "b_issuer": _cell("Passed"),
                          "c_issuer": _cell("Passed"), "d_issuer": _cell("Passed")},
                 "ghost": {"a_issuer": _cell("Failed"), "b_issuer": _cell("Failed")}})
    run = report.ReportRun.of_matrix(m)
    assert report.in_report(run, "issuance", "a_issuer", "heidi")          # drawn, passed
    assert report.in_report(run, "issuance", "b_issuer", "heidi")          # drawn, failed
    assert not report.in_report(run, "issuance", "c_issuer", "heidi")      # testing-side stop
    assert report.drawn(run, "issuance", "c_issuer", "heidi")              # ...but drawn
    assert not report.in_report(run, "issuance", "d_issuer", "heidi")      # skipped
    assert not report.in_report(run, "issuance", "a_issuer", "ghost")      # wallet left out
    assert not report.drawn(run, "issuance", "a_issuer", "ghost")
    # The same check on a recorded run, from its stored tokens.
    entry = {"cells": {"issuance": {w: {a: (c["outcome"] + (f':{c["reason"]}' if c["reason"] else ""))
                                        for a, c in cells.items()}
                                    for w, cells in m["issuance"].items()}}}
    erun = report.ReportRun.of_entry(entry)
    assert {k for k in run.cells if report.in_report(run, k[0], k[2], k[1])} == \
        {k for k in erun.cells if report.in_report(erun, k[0], k[2], k[1])}


def test_every_figure_of_a_run_counts_the_same_cells():
    m = _run_like()
    m["issuance"]["heidi"]["q_issuer"] = _cell("Passed")   # q is drawn now
    layout = visible_layout(m)
    counts = report.state_counts(m)
    headline = counts["pass"] + counts["fail"] + counts["incon"]
    assert headline == sum(c["total"] for c in layout)
    rows = [report._row_total(m, flow, agent) for c in layout for b in c["blocks"]
            for flow, agent in b["rows"]]
    assert headline == sum(t for _, t in rows)
    # The run's own history entry, under its own hiding, says the same.
    entry = report.history_entry({**m, "run_ts": "2026-11-25_14-39-13", "totals": {}})
    assert run_tally(entry) == (counts["pass"], headline)
    assert collection_tallies(entry, m["agent_groups"]) == \
        {c["name"]: (c["passed"], c["total"]) for c in layout if c["total"]}

# --- iter-4.3: count bars ---------------------------------------------------------------------------

_BAR_GROUPS = {"hovi_issuer": "Pension demo", "talao_pid_issuer": "FIDES Community"}


def _night(ts, n, heidi_pass, agents=None, extra=None):
    """A recorded run: `n` issuers, all passed by hovi (so every row is drawn) and `heidi_pass`
    of them passed by heidi. It counts 2n test cases, n + heidi_pass of them passed."""
    names = agents or [f"a{i:03d}_issuer" for i in range(n)]
    heidi = {a: ("Passed" if i < heidi_pass else "Failed:rejected") for i, a in enumerate(names)}
    cells = {"heidi": heidi, "hovi": {a: "Passed" for a in names}}
    cells.update(extra or {})
    return {"run_ts": ts, "totals": {}, "wallets": {}, "no_report": [], "cells": {"issuance": cells}}


def _runs_of(history, current, groups=None):
    return report.chart_runs(history, current, groups or {}, None)


def test_the_chart_shows_the_week_and_the_earlier_runs_that_changed_a_lot():
    history = [
        _night("2026-10-01_22-00-00", 20, 10),                  # first run: nothing to compare
        _night("2026-10-02_22-00-00", 20, 11),                  # 30 -> 31 passes: not major
        _night("2026-10-03_22-00-00", 30, 10),                  # 60 test cases from 40: major
        _night("2026-10-04_22-00-00", 30, 11),                  # 41 -> 40 passes
        _night("2026-11-24_22-00-00", 30, 12),                  # in the week
        _night("2026-11-25_22-00-00", 30, 12)]
    runs = _runs_of(history, "2026-11-25_22-00-00")
    sel = report.chart_selection(runs)
    assert [r["ts"][:10] for r in sel["shown"]] == ["2026-10-03", "2026-11-24", "2026-11-25"]
    assert sel["why"] == {"2026-10-03_22-00-00": ["test cases 40 → 60", "passed 31 → 40"]}
    # A break stands before 3 Oct (two runs skipped) and before 24 Nov (one run).
    assert {ts[:10]: len(v) for ts, v in sel["breaks"].items()} == {"2026-10-03": 2,
                                                                       "2026-11-24": 1}
    assert report.chart_selection(runs, week_only=True)["breaks"] == {}


def test_a_collection_joining_or_leaving_is_a_major_change_and_outages_are_not_compared():
    groups = _BAR_GROUPS
    a = _night("2026-10-01_22-00-00", 10, 5, ["hovi_issuer"] * 0 or [f"x{i}_issuer" for i in range(10)])
    pension = _night("2026-10-02_22-00-00", 10, 5, ["hovi_issuer"] + [f"x{i}_issuer" for i in range(9)])
    both = _night("2026-10-03_22-00-00", 10, 5, ["hovi_issuer", "talao_pid_issuer"]
                  + [f"x{i}_issuer" for i in range(8)])
    now = _night("2026-11-25_22-00-00", 10, 5)
    runs = report.chart_runs([a, pension, both, now], now["run_ts"], groups, None)
    sel = report.chart_selection(runs)
    # 2 Oct: Pension demo appears (1 -> ...); 3 Oct: FIDES Community joins.
    assert sel["why"]["2026-10-02_22-00-00"] == ["Pension demo joined"]
    assert sel["why"]["2026-10-03_22-00-00"] == ["FIDES Community joined"]
    # An outage is never a major-change run and never the run others are compared with.
    errors = {"heidi": {f"x{i}_issuer": "Error" for i in range(10)},
              "hovi": {"x0_issuer": "Passed"}}
    storm = {"run_ts": "2026-10-04_22-00-00", "totals": {}, "wallets": {}, "no_report": [],
             "cells": {"issuance": errors}}
    runs2 = report.chart_runs([a, storm, now], now["run_ts"], groups, None)
    assert [r["outage"] for r in runs2] == [False, True, False]
    assert "2026-10-04_22-00-00" not in report.chart_selection(runs2)["why"]


def test_at_most_six_earlier_runs_and_never_more_than_24_slots():
    history = [_night(f"2026-0{m}-01_22-00-00", 10 * 2 ** m, 5) for m in range(1, 9)]
    history.append(_night("2026-11-25_22-00-00", 10, 5))
    runs = _runs_of(history, "2026-11-25_22-00-00")
    sel = report.chart_selection(runs)
    earlier = [r for r in sel["shown"] if r["ts"] not in sel["week"]]
    assert len(earlier) == 6 and earlier[-1]["ts"].startswith("2026-08")
    week = [_night(f"2026-11-{d:02d}_{h:02d}-00-00", 10, 5) for d in (24, 25) for h in range(0, 24, 1)]
    runs = _runs_of(week, "2026-11-25_22-00-00")
    sel = report.chart_selection(runs)
    assert len(sel["shown"]) + len(sel["breaks"]) <= report.MAX_SLOTS
    assert len(sel["shown"]) == 14 and sel["shown"][-1]["ts"] == "2026-11-25_22-00-00"


def test_the_count_axis_steps_and_the_panel_heights_share_one_scale():
    assert [report.bar_step(n) for n in (89, 140, 72, 4, 600)] == [20, 25, 20, 5, 100]
    history = [_night("2026-11-24_22-00-00", 40, 10, agents=["hovi_issuer"] + [f"x{i}_issuer" for i in range(39)]),
               _night("2026-11-25_22-00-00", 30, 10)]
    out = report.render_bars(history, "2026-11-25_22-00-00", _BAR_GROUPS, None, detailed=True)
    # biggest bar 80 -> step 20, niceMax 80, k = 2: the All plot is 160px tall.
    heights = [float(h) for h in re.findall(r'<svg class="tr-plot[^"]*" width="100%" height="([\d.]+)"', out)]
    assert heights[0] == 160 + report.BAR_TOP + report.BRACKET_PAD + 12


def test_a_bar_segment_sits_at_the_documented_height_with_a_one_pixel_gap():
    history = [_night("2026-11-24_22-00-00", 20, 10), _night("2026-11-25_22-00-00", 20, 10)]
    out = report.render_bars(history, "2026-11-25_22-00-00", {}, None, detailed=False)
    # 30 passed, 10 failed: step 10, niceMax 40, k = 4, top = 4. Passed 0..30, failed 30..40.
    segs = re.findall(r'<line class="seg seg-(\w+)" x1="[\d.]+%" x2="[\d.]+%" y1="([\d.]+)" '
                      r'y2="([\d.]+)"/>', out)
    assert segs[0] == ("pass", "45.0", "164.0")      # y(30) = 4 + 4*(40-30) = 44, +1 gap
    assert segs[1] == ("fail", "5.0", "44.0")        # y(40) = 4, +1 gap, down to y(30) = 44


def test_each_bar_is_labelled_and_titled_with_its_split_and_percentage():
    history = [_night("2026-11-24_22-00-00", 20, 10), _night("2026-11-25_22-00-00", 20, 10)]
    out = report.render_bars(history, "2026-11-25_22-00-00", {}, None, detailed=False)
    assert ("<title>25 Nov 2026, 22:00 · all collections: 30 passed, 10 failed, 0 no verdict, "
            "40 test cases (75% passed)</title>") in out
    assert ">30/40</text>" in out


def test_summary_chart_is_the_week_only_and_a_lone_run_gets_a_note():
    old = _night("2026-10-01_22-00-00", 20, 10)
    now = _night("2026-11-25_22-00-00", 20, 10)
    out = report.render_bars([old, now], now["run_ts"], {}, None, detailed=False)
    assert "No other run in the last 7 days; the detailed view shows the earlier runs." in out
    assert "<svg" not in out
    more = _night("2026-11-24_22-00-00", 20, 10)
    out = report.render_bars([old, more, now], now["run_ts"], {}, None, detailed=False)
    assert "<svg" in out and "last 7 days" in out and "gl-break" not in out
    # Detailed has no such note, and bracket and break glyphs show.
    det = report.render_bars([old, more, now], now["run_ts"], {}, None, detailed=True)
    assert "No other run" not in det and 'class="week"' in det


def test_detailed_chart_has_a_panel_per_collection_that_has_a_bar_and_names_no_hidden_row():
    names = ["hovi_issuer", "talao_pid_issuer"]
    h1 = _night("2026-11-24_22-00-00", 2, 1, names)
    h2 = _night("2026-11-25_22-00-00", 2, 1, names)
    h2["cells"]["issuance"]["ghost"] = {"secret_agent_issuer": "Failed:rejected"}
    out = report.render_bars([h1, h2], h2["run_ts"], _BAR_GROUPS, None, detailed=True)
    assert out.count('class="tr-panel"') == 3
    assert "Pension demo" in out and "FIDES Community" in out
    assert "secret" not in out.lower() and "ghost" not in out.lower()


def test_a_collection_not_in_the_current_run_says_when_it_last_ran():
    names = ["hovi_issuer", "talao_pid_issuer"]
    h1 = _night("2026-11-23_22-00-00", 2, 1, names)
    h2 = _night("2026-11-24_22-00-00", 2, 1, ["hovi_issuer", "a1_issuer"])
    h3 = _night("2026-11-25_22-00-00", 2, 1, ["hovi_issuer", "a1_issuer"])
    out = report.render_bars([h1, h2, h3], h3["run_ts"], _BAR_GROUPS, None, detailed=True)
    assert 'not in this run;</span> <span class="tr-clause">last run 23\u00a0Nov\u00a02026:' in out


def test_an_outage_gets_an_amber_mark_and_its_figures_stay():
    names = [f"x{i}_issuer" for i in range(10)]
    storm = {"run_ts": "2026-11-24_22-00-00", "totals": {}, "wallets": {}, "no_report": [],
             "cells": {"issuance": {"heidi": {a: "Error" for a in names},
                                    "hovi": {names[0]: "Passed"}}}}
    now = _night("2026-11-25_22-00-00", 10, 5)
    out = report.render_bars([storm, now], now["run_ts"], {}, None, detailed=False)
    assert "outage: 10 of 11 test cases ended in an error, which points to the test " \
           "environment, not the wallets." in out
    assert "gl-outage" in out
    assert "◇ marks a test-environment outage." in out
    table = report.render_run_table([storm, now], now["run_ts"], {}, None)
    assert "outage: 10 of 11 ended in an error" in table
    assert report.is_outage(2, 3) and not report.is_outage(1, 2) and not report.is_outage(0, 0)


def test_the_status_band_says_so_when_most_test_cases_ended_in_an_error():
    cells = {"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Error"),
                       "c_issuer": _cell("Error")}}
    m = _matrix(cells)
    out = render_status(m, visible_layout(m))
    assert ("Most test cases in this run ended in an error (2 of 3), which points to a "
            "test-environment outage rather than the wallets.") in out
    calm = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed", "rejected")}})
    assert "outage" not in render_status(calm, visible_layout(calm))


def test_the_run_table_lists_every_run_newest_first_with_why_it_is_in_the_chart_and_builds():
    old = _night("2026-10-01_22-00-00", 20, 10)
    mid = _night("2026-10-02_22-00-00", 30, 10)
    mid["wallets"] = {"heidi": {"version_name": "1.2.0", "version_code": "7"},
                      "ghost": {"version_name": "9", "version_code": "9"}}
    old["wallets"] = {"heidi": {"version_name": "1.1.0", "version_code": "6"},
                      "ghost": {"version_name": "8", "version_code": "8"}}
    now = _night("2026-11-25_22-00-00", 30, 10)
    out = report.render_run_table([old, mid, now], now["run_ts"], {}, None)
    dates = re.findall(r'<th scope="row" class="when">([^<]+)', out)
    assert dates == ["25 Nov 2026, 22:00", "2 Oct 2026, 22:00", "1 Oct 2026, 22:00"]
    assert "test cases 40 → 60" in out
    assert 'data-label="In the chart">last 7 days<' in out
    assert 'data-label="Builds">Heidi 1.2.0<' in out        # drawn wallets only; ghost is not drawn
    assert "Ghost" not in out and "ghost" not in out
    assert "30 failed" not in out and "10 failed · 0 no verdict" in out


def test_since_keeps_a_pair_the_earlier_report_left_out_and_says_so():
    m = _matrix({"gataca": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")},
                 "heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")}})
    previous = {"run_ts": "2026-09-24_14-00-53", "cells": {"issuance": {
        "gataca": {"a_issuer": "Failed:rejected", "b_issuer": "Passed"},
        "heidi": {"a_issuer": "Passed", "b_issuer": "Passed"}}}}
    report.annotate_changes(m, previous)
    out = report._change_sentences(m, previous)
    # gataca x a_issuer was left out then? a_issuer passed with heidi, so it was drawn; gataca
    # passed b: drawn. Nothing was left out.
    assert "left out of the report" not in out
    previous2 = {"run_ts": "2026-09-24_14-00-53", "cells": {"issuance": {
        "gataca": {"a_issuer": "Failed:rejected", "b_issuer": "Failed:rejected"}}}}
    report.annotate_changes(m, previous2)
    out = report._change_sentences(m, previous2)
    assert ("2 of the 2 were left out of the report of 24 Sep 2026, because their wallet, issuer "
            "or verifier passed nothing then; they are compared here so that a change since "
            "then shows.") in out


# --- iter-4.3: Blocked ------------------------------------------------------------------------------

_TYPES = {"pid_issuer": {"name": "PID as SD-JWT"}, "pid_verifier": {"name": "PID as SD-JWT"}}
_BGROUPS = {"pid_issuer": "EUDI credentials", "pid_verifier": "EUDI credentials",
            "other_issuer": "EUDI credentials", "other_verifier": "EUDI credentials"}


def _blocked_matrix(issued_pid=False, verifier_reason="no_match"):
    iss = {"heidi": {"pid_issuer": _cell("Passed"), "other_issuer": _cell("Passed")},
           "gataca": {"pid_issuer": _cell("Passed" if issued_pid else "Failed", None if issued_pid
                                          else "rejected"), "other_issuer": _cell("Passed")}}
    ver = {"heidi": {"pid_verifier": _cell("Passed"), "other_verifier": _cell("Passed")},
           "gataca": {"pid_verifier": _cell("Failed", verifier_reason),
                      "other_verifier": _cell("Passed")}}
    return _matrix(iss, ver, groups=_BGROUPS, types=_TYPES)


def test_a_verification_with_no_match_is_blocked_when_the_wallet_did_not_get_the_type():
    run = report.ReportRun.of_matrix(_blocked_matrix())
    assert run.blocked == {("verification", "gataca", "pid_verifier"): ("PID as SD-JWT", True)}
    # The wallet did receive a PID: the same answer is a real verdict.
    assert report.ReportRun.of_matrix(_blocked_matrix(issued_pid=True)).blocked == {}
    # Other reasons are never blocked.
    assert report.ReportRun.of_matrix(_blocked_matrix(verifier_reason="rejected")).blocked == {}
    assert report.ReportRun.of_matrix(_blocked_matrix(verifier_reason="nothing_to_present")).blocked


def test_an_untyped_collection_is_one_type():
    groups = {"p_issuer": "Pension demo", "q_issuer": "Pension demo", "q_verifier": "Pension demo"}
    m = _matrix({"heidi": {"p_issuer": _cell("Passed"), "q_issuer": _cell("Passed")},
                 "gataca": {"p_issuer": _cell("Failed", "rejected"),
                            "q_issuer": _cell("Failed", "rejected")}},
                {"heidi": {"q_verifier": _cell("Passed")},
                 "gataca": {"q_verifier": _cell("Failed", "no_match")}}, groups=groups)
    run = report.ReportRun.of_matrix(m)
    assert run.blocked == {("verification", "gataca", "q_verifier"): ("Pension demo", False)}
    td = report._outcome_td(m["verification"]["gataca"]["q_verifier"], None,
                            run.blocked[("verification", "gataca", "q_verifier")])
    assert "Blocked: the wallet held no credential from the Pension demo to present" in td


def test_a_blocked_cell_has_its_own_glyph_tooltip_key_item_and_reason_count():
    m = _blocked_matrix()
    layout = visible_layout(m)
    shown = shown_cells(layout)
    results = render_results(m, layout, shown, Path("."), False)
    assert 'class="cell s-blocked"' in results
    assert ("Blocked: the wallet held no PID as SD-JWT to present, because its issuance of that "
            "type did not pass in this run. No verdict on the wallet or the verifier.") in results
    assert 'class="g g-blocked"' in results
    key = render_key(m, shown)
    assert ("<strong>Blocked</strong> or <strong>not delivered</strong> — the test case could "
            "not run to a verdict. Either the wallet had no credential of the requested type, "
            "because its issuance of that type did not pass in this run, or the offer or "
            "request link never reached the wallet. No verdict on the wallet, the issuer or the "
            "verifier.") in key
    assert "<dt>Blocked</dt>" in key and "<dt>No match</dt>" not in key
    assert key.index("Inconclusive") < key.index("<strong>Blocked</strong>")
    # The flow line says "1 blocked" where it would say "1 no match".
    assert "1 blocked" in report.render_flow_line(m, shown)


def test_blocked_counts_like_inconclusive_and_the_switch_takes_it_out_of_every_figure(monkeypatch):
    m = _blocked_matrix()
    layout = visible_layout(m)
    counts = report.state_counts(m)
    assert (counts["pass"], counts["fail"], counts["incon"]) == (6, 1, 0)
    assert report.blocked_counts(m) == (1, 1)
    out = render_status(m, layout)
    assert '<span class="figure">6 of 8</span>' in out
    assert "1 failed" in out and "1 blocked" in out and "0 inconclusive" in out
    assert sum(c["total"] for c in layout) == 8
    monkeypatch.setattr(report, "BLOCKED_COUNTS", False)
    assert report.blocked_counts(m) == (1, 0)
    out = render_status(m, visible_layout(m))
    assert '<span class="figure">6 of 7</span>' in out and "1 blocked" in out
    # A history entry reads the same switch.
    entry = report.history_entry({**m, "totals": {}})
    assert sum(report.run_figures(entry, _BGROUPS, report.matrix_type_keys(m))["all"]) == 7


def test_a_blocked_cell_in_a_history_run_is_grey_in_its_bar():
    m = _blocked_matrix()
    entry = report.history_entry({**m, "totals": {}})
    figs = report.run_figures(entry, _BGROUPS, report.matrix_type_keys(m))
    assert figs["all"] == (6, 1, 1)           # passed, failed, no verdict (the blocked cell)


def test_inconclusive_is_grey_and_amber_is_left_to_the_outage_mark():
    assert report.TOKENS["incon"] not in report.SVG_INCON
    assert report.TOKENS["muted"] in report.SVG_INCON
    assert report.TOKENS["none"] == "#8f8ca3"


# --- iter-4.3: what each view holds -------------------------------------------------------------

def test_the_flow_line_and_the_device_note_are_detailed_only_and_the_hint_names_the_table():
    m = _blocked_matrix()
    layout = visible_layout(m)
    assert 'class="sec flowline detail-only" id="flow"' in report.render_flow_line(m, shown_cells(layout))
    assert "the full run history with its table" in report.VIEW_SWITCH
    assert "the history by collection" not in report.VIEW_SWITCH


def test_history_has_a_summary_chart_a_detailed_chart_and_the_detailed_only_table():
    old = _night("2026-11-23_22-00-00", 20, 10)
    mid = _night("2026-11-24_22-00-00", 20, 10)
    now = _night("2026-11-25_22-00-00", 20, 10)
    m = _matrix({"heidi": {"a000_issuer": _cell("Passed")}})
    m["run_ts"] = now["run_ts"]
    m["compared_to"] = None
    out = report.render_history(m, visible_layout(m), set(), [old, mid, now])
    assert 'class="hist-part summary-only"><h3>Test cases per run, last 7 days</h3>' in out
    assert 'class="hist-part detail-only"><h3>Test cases per run</h3>' in out
    assert 'class="hist-part run-table detail-only"><h3>Run history</h3>' in out
    assert "By collection" not in out and "Recorded runs" not in out and "Chart data" not in out


# --- iter-4.4: Not delivered --------------------------------------------------------------------

def _undelivered_matrix(role="verification"):
    ok = _cell("Passed")
    lost = _cell("Failed", "unroutable", detail="Could not deliver x: nothing opens it")
    if role == "verification":
        return _matrix({"heidi": {"a_issuer": ok}, "gataca": {"a_issuer": ok}},
                       {"heidi": {"v_verifier": ok}, "gataca": {"v_verifier": lost}},
                       groups={"a_issuer": "A", "v_verifier": "A"})
    return _matrix({"heidi": {"a_issuer": ok, "b_issuer": ok},
                    "gataca": {"a_issuer": ok, "b_issuer": lost}},
                   groups={"a_issuer": "A", "b_issuer": "A"})


def test_a_failed_unroutable_cell_is_not_delivered_in_any_role_and_an_error_is_not():
    for role, flow in (("verification", "verification"), ("issuance", "issuance")):
        run = report.ReportRun.of_matrix(_undelivered_matrix(role))
        [(key, kind)] = run.kind.items()
        assert key[0] == flow and kind == "undelivered" and key in run.blocked
    m = _undelivered_matrix()
    m["verification"]["gataca"]["v_verifier"] = _cell("Error", "unroutable")
    assert report.ReportRun.of_matrix(m).kind == {}
    assert report.display_state(_cell("Error", "unroutable")) == "incon"


def test_a_not_delivered_cell_shares_the_blocked_glyph_with_its_own_label_and_tooltip():
    for role, link, service in (("verification", "request", "verifier"),
                                ("issuance", "offer", "issuer")):
        m = _undelivered_matrix(role)
        layout = visible_layout(m)
        out = render_results(m, layout, shown_cells(layout), Path("."), False)
        assert 'class="cell s-undelivered"' in out and 'aria-label="Not delivered"' in out
        assert (f"Not delivered: the {link} link never reached the wallet, because no app on the "
                f"phone opens it. No verdict on the wallet or the {service}.\n"
                "Could not deliver x: nothing opens it") in out
        assert '<span class="reason detail-only">not delivered</span>' in out
        assert "g-blocked" in out
    key = render_key(m, shown_cells(visible_layout(m)))
    assert "<strong>Blocked</strong> or <strong>not delivered</strong>" in key
    assert "<dt>Not delivered</dt>" in key and "· 1 in the matrix" in key
    assert "unroutable" not in key.lower()


def test_not_delivered_counts_like_blocked_and_the_split_names_both():
    m = _blocked_matrix()
    m["issuance"]["gataca"]["other_issuer"] = _cell("Failed", "unroutable")
    layout = visible_layout(m)
    out = render_status(m, layout)
    assert "1 failed" in out and "0 inconclusive" in out
    assert out.index("1 blocked") < out.index("1 not delivered")
    assert "0 inconclusive<span class=\"sep\"> · </span><span class=\"blocked-n\"" in out
    assert report.kind_counts(m) == {"blocked": 1, "undelivered": 1}
    assert report.blocked_counts(m) == (2, 2)
    entry = report.history_entry({**m, "totals": {}})
    figs = report.run_figures(entry, _BGROUPS, report.matrix_type_keys(m))
    assert figs["all"][2] == 2            # both are the grey "no verdict" segment


def test_the_not_delivered_label_is_the_categorys_text_and_the_flow_line_uses_its_short_name():
    meta = report.FAILURE_CATEGORIES["unroutable"]
    assert (meta["label"], meta["short"]) == ("Not delivered", "not delivered")
    assert meta["description"].startswith("The link never reached the wallet: no app on the phone")
    m = _undelivered_matrix()
    assert "1 not delivered" in report.render_flow_line(m, shown_cells(visible_layout(m)))


# --- iter-4.4: dropped out and back -------------------------------------------------------------

_DROP_GROUPS = {"a_issuer": "A", "b_issuer": "A", "v_verifier": "A"}


def _drop_run(ts, heidi=True, gataca=True, b_issuer=True):
    """hovi passes a_issuer always; heidi / gataca pass a and b; b_issuer passes with them."""
    iss = {"hovi": {"a_issuer": "Passed", "b_issuer": "Failed:rejected"}}
    iss["heidi"] = {"a_issuer": "Passed" if heidi else "Failed:rejected",
                    "b_issuer": "Passed" if heidi and b_issuer else "Failed:rejected"}
    iss["gataca-jwk"] = {"a_issuer": "Passed" if gataca else "Failed:rejected",
                         "b_issuer": "Passed" if gataca and b_issuer else "Failed:rejected"}
    return {"run_ts": ts, "totals": {}, "wallets": {}, "no_report": [], "cells": {"issuance": iss}}


def test_a_wallet_or_service_that_passed_nothing_is_named_as_dropped_out_then_back():
    runs = report.chart_runs([_drop_run("2026-11-23_22-00-00"),
                              _drop_run("2026-11-24_22-00-00", heidi=False),
                              _drop_run("2026-11-25_22-00-00", b_issuer=False),
                              _drop_run("2026-11-26_22-00-00")], "2026-11-26_22-00-00",
                             _DROP_GROUPS)
    assert runs[0]["drop"]["out"] == []
    assert runs[1]["drop"]["out"] == ["Heidi"] and runs[1]["drop"]["back"] == []
    # 25 Nov: heidi is back; b_issuer passed with nobody, so it dropped out (wallets first).
    assert runs[2]["drop"]["back"] == ["Heidi"] and runs[2]["drop"]["out"] == ["B issuer"]
    assert runs[3]["drop"]["back"] == ["B issuer"] and runs[3]["drop"]["out"] == []
    # The wallet column carries its variant.
    gone = report.chart_runs([_drop_run("2026-11-23_22-00-00"),
                              _drop_run("2026-11-24_22-00-00", gataca=False)],
                             "2026-11-24_22-00-00", _DROP_GROUPS)
    assert gone[1]["drop"]["out"] == ["Gataca (jwk)"]


def test_an_entity_that_was_not_tested_is_not_dropped_out():
    now = _drop_run("2026-11-24_22-00-00")
    del now["cells"]["issuance"]["heidi"]
    runs = report.chart_runs([_drop_run("2026-11-23_22-00-00"), now], "2026-11-24_22-00-00", {})
    assert runs[1]["drop"]["out"] == []


def test_a_wallet_dropping_out_is_a_trigger_agents_are_not_and_it_shows_in_the_table_and_bars():
    history = [_drop_run("2026-10-01_22-00-00"), _drop_run("2026-10-02_22-00-00", heidi=False),
               _drop_run("2026-10-03_22-00-00"),
               _drop_run("2026-11-25_22-00-00"), _drop_run("2026-11-26_22-00-00", b_issuer=False)]
    runs = report.chart_runs(history, "2026-11-26_22-00-00", _DROP_GROUPS)
    sel = report.chart_selection(runs)
    assert sel["why"]["2026-10-02_22-00-00"][-1] == "Heidi dropped out"
    assert sel["why"]["2026-10-03_22-00-00"][-1] == "Heidi back"
    assert "2026-11-26_22-00-00" not in sel["why"]          # b_issuer is an agent: no trigger
    table = render_run_table(history, "2026-11-26_22-00-00", _DROP_GROUPS, None)
    assert "<th scope='col'>Dropped out · back · joined</th>" in table
    assert "Dropped out: Heidi</span>" in table and "Back: Heidi</span>" in table
    assert "Dropped out: B issuer</span>" in table
    bars = report.render_bars(history, "2026-11-26_22-00-00", _DROP_GROUPS, None, detailed=False)
    assert "· dropped out: B issuer" in bars


def test_the_overview_names_what_dropped_out_since_the_run_before():
    now = _drop_run("2026-11-25_22-00-00", heidi=False)
    history = [_drop_run("2026-11-24_22-00-00"), now]
    m = _matrix({"hovi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed", "rejected")},
                 "heidi": {"a_issuer": _cell("Failed", "rejected"), "b_issuer": _cell("Failed")},
                 "gataca-jwk": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")}},
                groups=_DROP_GROUPS)
    m["run_ts"] = now["run_ts"]
    line = report.dropped_note(m, history)
    assert line == ("Dropped out since the run of 24 Nov 2026 (passed nothing, so not shown): "
                    "Heidi.")
    assert line in render_status(m, visible_layout(m), line)
    assert report.dropped_note(m, [history[0]]) == ""


def test_the_builds_column_names_no_wallet_the_current_report_hides_and_marks_a_code_only_move():
    a = _drop_run("2026-11-23_22-00-00")
    a["wallets"] = {"heidi": {"version_name": "1.0", "version_code": "1"},
                    "hovi": {"version_name": "1.3.0", "version_code": "29"}}
    b = _drop_run("2026-11-24_22-00-00")
    b["wallets"] = {"heidi": {"version_name": "1.1", "version_code": "2"},
                    "hovi": {"version_name": "1.3.0", "version_code": "34"}}
    now = _drop_run("2026-11-25_22-00-00", heidi=False)
    now["wallets"] = b["wallets"]
    out = render_run_table([a, b, now], now["run_ts"], _DROP_GROUPS, None)
    assert 'data-label="Builds">Heidi 1.1, Hovi 1.3.0 (34)' not in out      # heidi is hidden now
    assert 'data-label="Builds">Hovi 1.3.0 (34)<' in out
    assert "Heidi" not in re.findall(r'data-label="Builds">([^<]*)<', out)[0]


def test_a_build_change_across_a_night_with_no_entry_still_shows():
    a = _drop_run("2026-11-23_22-00-00")
    a["wallets"] = {"hovi": {"version_name": "1.0", "version_code": "1"}}
    gap = _drop_run("2026-11-24_22-00-00")
    gap["wallets"] = {}
    b = _drop_run("2026-11-25_22-00-00")
    b["wallets"] = {"hovi": {"version_name": "1.1", "version_code": "2"}}
    assert report._builds_changed(b, [gap, a], {"hovi"}) == ["Hovi 1.1"]


# --- iter-4.4: the testing-tool changelog -------------------------------------------------------

def _git(repo, *args, when=None):
    import os
    import subprocess
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    if when:
        env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "tag.gpgSign=false", "-c", "commit.gpgSign=false", "-C", str(repo),
                    *args], check=True, capture_output=True, env=env)


def _tagged_repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "first")
    _git(tmp_path, "tag", "-a", "v2026.11.19", "-m",
         "Follows the new screens of Gataca 2.6.5.\n\nwallet: gataca 2.6.5\n"
         "WALLET: toppan 1.6.2 from 2026-11-20", when="2026-11-19T10:00:00+00:00")
    _git(tmp_path, "tag", "light")
    _git(tmp_path, "tag", "-a", "v2026.12.01", "-m", "A tool-wide release.",
         when="2026-12-01T10:00:00+00:00")
    return tmp_path


def test_the_tags_of_a_repository_are_read_without_fetching(tmp_path):
    changes = report.load_tool_changes(_tagged_repo(tmp_path), fetch=False)
    assert [c["tag"] for c in changes] == ["v2026.11.19", "v2026.12.01"]    # "light" is ignored
    first = changes[0]
    assert first["date"] == "2026-11-19"
    assert first["note"] == "Follows the new screens of Gataca 2.6.5."
    assert first["wallets"] == [("gataca", "2.6.5", None), ("toppan", "1.6.2", "2026-11-20")]
    assert changes[1]["wallets"] == []


def test_no_repository_or_no_tags_is_no_entries_and_never_an_error(tmp_path):
    assert report.load_tool_changes(tmp_path, fetch=False) == []
    assert report.load_tool_changes(tmp_path / "missing", fetch=False) == []
    _git(tmp_path, "init", "-q")
    assert report.load_tool_changes(tmp_path, fetch=False) == []


def test_a_fetch_that_fails_is_one_line_and_the_local_tags_are_used(tmp_path, capsys):
    repo = _tagged_repo(tmp_path)           # no remote called origin: the fetch fails
    assert len(report.load_tool_changes(repo, fetch=True)) == 2
    assert "tag fetch failed" in capsys.readouterr().err


def test_a_long_note_is_cut_and_a_message_with_no_wallet_lines_is_tool_wide():
    note, wallets = report.parse_tag_message("x" * 150)
    assert len(note) == report.TOOL_NOTE_MAX and wallets == []
    assert report.parse_tag_message("wallet: heidi 1.0.8\nNote after.") == (
        "Note after.", [("heidi", "1.0.8", None)])


def _tool_history():
    """Runs 1, 2, 3 Nov and 20, 21 Nov (a break between); heidi 1.0.8 first seen on 21 Nov."""
    out = []
    for ts in ("2026-11-01_22-00-00", "2026-11-02_22-00-00", "2026-11-03_22-00-00",
               "2026-11-20_22-00-00", "2026-11-21_22-00-00"):
        r = _night(ts, 10, 5)
        r["wallets"] = {"heidi": {"version_name": "1.0.8" if ts >= "2026-11-21" else "1.0.7",
                                  "version_code": "1"}}
        out.append(r)
    return out


def _change(tag, date, wallets, note="Note."):
    return {"tag": tag, "date": date, "note": note, "wallets": wallets}


def test_entries_are_kept_between_the_oldest_run_and_the_current_one_and_unknown_wallets_skip(capsys):
    history = _tool_history()
    prep = report.prepare_tool_changes(
        [_change("old", "2026-10-01", [("heidi", "1.0.8", None)]),
         _change("later", "2026-11-22", [("heidi", "1.0.8", None)]),
         _change("ok", "2026-11-20", [("heidi", "1.0.8", None), ("nobody", "1", None)]),
         _change("wide", "2026-11-03", [])], history, "2026-11-21_22-00-00")
    assert [e["tag"] for e in prep["wallet"]] == ["ok"] and prep["wallet"][0]["n"] == 1
    assert prep["wallet"][0]["start"].isoformat() == "2026-11-21"      # first run with 1.0.8
    assert [e["tag"] for e in prep["wide"]] == ["wide"]
    assert 'unknown wallet "nobody"' in capsys.readouterr().err
    assert report.prepare_tool_changes([], history, "2026-11-21_22-00-00") == {"wallet": [],
                                                                                 "wide": []}


def _slots_for(history, current):
    runs = report.chart_runs(history, current, {}, None)
    sel = report.chart_selection(runs)
    slots = []
    for r in sel["shown"]:
        if r["ts"] in sel["breaks"]:
            slots.append(("break", sel["breaks"][r["ts"]]))
        slots.append(("run", r))
    return slots


def test_a_day_sits_on_the_axis_at_a_break_slots_centre_or_the_next_slots_left_edge():
    history = [_night("2026-10-01_22-00-00", 10, 5), _night("2026-10-02_22-00-00", 10, 5),
              _night("2026-10-03_22-00-00", 10, 5)] + [
        _night("2026-11-24_22-00-00", 10, 5), _night("2026-11-25_22-00-00", 10, 5)]
    slots = _slots_for(history, "2026-11-25_22-00-00")
    day = lambda s: datetime.strptime(s, "%Y-%m-%d").date()
    n = len(slots)
    kinds = [k for k, _ in slots]
    assert kinds == ["break", "run", "run"]
    b = kinds.index("break")
    first, last = report._slot_days(slots[b])
    assert report.tool_pos(slots, last) == pytest.approx((b + .5) / n * 100)
    nxt = report.tool_pos(slots, day("2026-11-25"))
    assert nxt == pytest.approx((n - 1) / n * 100)


def _entry_for(n, date, start, tag="t", given=False):
    return {"n": n, "wallet": "Heidi", "version": "1.0.8", "tag": tag, "given": given,
            "date": datetime.strptime(date, "%Y-%m-%d").date(),
            "start": datetime.strptime(start, "%Y-%m-%d").date() if start else None}


def test_the_strip_draws_a_line_a_tick_and_a_number_with_the_documented_titles():
    slots = _slots_for(_tool_history(), "2026-11-21_22-00-00")
    svg, nums = report.notes_strip(slots, [_entry_for(1, "2026-11-21", "2026-11-03")])
    assert nums == [1] and 'class="nl"' in svg and 'class="nt"' in svg and ">1</text>" in svg
    assert ("1. Heidi 1.0.8: first run with it 3 Nov 2026; testing tool updated on "
            "21 Nov 2026 (t).") in svg
    svg, _ = report.notes_strip(slots, [_entry_for(1, "2026-11-21", "2026-11-03", given=True)])
    assert ("1. Heidi 1.0.8: affected from 3 Nov 2026; testing tool updated on 21 Nov 2026 "
            "(t).") in svg
    # No start, or a start that maps to the same place: the tick and the number only.
    svg, nums = report.notes_strip(slots, [_entry_for(2, "2026-11-21", None)])
    assert 'class="nl"' not in svg and ("2. Testing tool updated for Heidi 1.0.8 on 21 Nov 2026 "
                                        "(t).") in svg
    # A date before the first shown slot is not drawn.
    assert report.notes_strip(slots, [_entry_for(3, "2026-10-01", None)]) == ("", [])


def test_four_overlapping_entries_draw_three_lanes_and_all_four_stay_listed():
    history = _tool_history()
    slots = _slots_for(history, "2026-11-21_22-00-00")
    entries = [_entry_for(i, "2026-11-21", "2026-11-01") for i in range(1, 5)]
    svg, nums = report.notes_strip(slots, entries)
    assert nums == [1, 2, 3] and 'height="36"' in svg
    prep = {"wallet": [{**e, "wallet": "Heidi", "note": "n", "ts": "2026-11-21_22-00-00"}
                       for e in entries], "wide": []}
    listing = report.render_tool_changelog({**prep, "drawn": nums})
    assert re.findall(r'<td class="tl-n">(\d*)</td>', listing) == ["4", "3", "2", "1"]
    assert listing.count("not drawn under the chart") == 1      # only entry 4 lost its lane


def test_with_no_entries_nothing_about_the_changelog_is_rendered():
    history = _tool_history()
    m = _matrix({"heidi": {"a_issuer": _cell("Passed")}})
    m["run_ts"] = "2026-11-21_22-00-00"
    for tools in (None, [], [_change("later", "2026-12-24", [("heidi", "1", None)])]):
        out = report.render_history(m, visible_layout(m), set(), history, tools)
        assert "Testing tool update" not in out and "tr-notes" not in out
        assert "Numbered lines" not in out and "rh-tool" not in out


def test_the_number_agrees_in_the_chart_the_changelog_and_the_builds_line():
    history = _tool_history()
    m = _matrix({"heidi": {"a_issuer": _cell("Passed")}})
    m["run_ts"] = "2026-11-21_22-00-00"
    tools = [_change("v1", "2026-11-21", [("heidi", "1.0.8", None)], "Follows Heidi 1.0.8."),
             _change("v0", "2026-11-03", [])]
    out = report.render_history(m, visible_layout(m), set(), history, tools)
    assert "<h3>Testing tool changelog</h3>" in out and "Testing tool updates" not in out
    assert ('<tr><td class="tl-n">1</td><td class="tl-date">21 Nov 2026</td><td class="tl-who">'
            '<span class="tl-name">Heidi</span> <span class="tl-ver mono">1.0.8</span>'
            '<span class="tl-sub">first run with it 21 Nov 2026</span>') not in out   # start == date
    assert '<td class="tl-n">1</td><td class="tl-date">21 Nov 2026</td>' in out
    assert '<td class="tl-n"></td><td class="tl-date">3 Nov 2026</td>' in out
    assert '<span class="tl-all">All wallets</span>' in out
    assert '<text x="' in out and ">1</text>" in out
    assert '<span class="rh-tool">Testing tool updated for Heidi 1.0.8 (1)</span>' in out
    assert '<span class="rh-tool">Testing tool updated</span>' in out
    assert ("Numbered lines under the All collections panel mark testing-tool updates; the "
            "testing tool changelog below lists them.") in out
    assert out.index("Testing tool changelog") < out.index("Run history")


def _prep(*entries, wide=()):
    base = {"tag": "t", "note": "N.", "wallet": "Heidi", "version": "1.0.8", "ts": None,
            "given": False, "start": None}
    day = lambda d: datetime.strptime(d, "%Y-%m-%d").date()
    wallet = [{**base, "n": n, "date": day(d), **extra} for n, d, extra in entries]
    return {"wallet": wallet, "wide": [{"tag": "w", "note": note, "date": day(d), "ts": None}
                                       for d, note in wide]}


def test_the_changelog_is_newest_first_with_tool_wide_rows_mixed_in_by_date():
    day = lambda d: datetime.strptime(d, "%Y-%m-%d").date()
    prep = _prep((1, "2026-11-09", {}), (2, "2026-11-24", {}), (3, "2026-11-24", {}),
                 wide=[("2026-11-20", "Everything.")])
    out = report.render_tool_changelog({**prep, "drawn": [1, 2, 3]})
    rows = re.findall(r'<td class="tl-n">(\d*)</td><td class="tl-date">([^<]+)</td>', out)
    assert rows == [("3", "24 Nov 2026"), ("2", "24 Nov 2026"), ("", "20 Nov 2026"),
                    ("1", "9 Nov 2026")]
    assert '<td class="tl-who"><span class="tl-all">All wallets</span></td>' in out
    assert "Numbers match the lines under the All collections panel." in out
    assert report.render_tool_changelog({"wallet": [], "wide": []}) == ""
    assert "Numbers match" not in report.render_tool_changelog({**prep, "drawn": []})
    assert "not drawn under the chart" in report.render_tool_changelog({**prep, "drawn": []})


def test_the_changelog_says_affected_from_or_first_run_with_it_and_nothing_when_start_is_late():
    day = lambda d: datetime.strptime(d, "%Y-%m-%d").date()
    prep = _prep((1, "2026-11-24", {"start": day("2026-11-20"), "given": True}),
                 (2, "2026-11-24", {"start": day("2026-11-21")}),
                 (3, "2026-11-24", {"start": day("2026-11-24")}),
                 (4, "2026-11-24", {"start": day("2026-11-26")}))
    out = report.render_tool_changelog({**prep, "drawn": [1, 2, 3, 4]})
    assert '<span class="tl-sub">affected from 20 Nov 2026</span>' in out
    assert '<span class="tl-sub">first run with it 21 Nov 2026</span>' in out
    assert out.count('class="tl-sub"') == 2                     # start >= date: no second line
    only = report.render_tool_changelog({**prep, "drawn": [1, 2, 3]})
    assert '<span class="tl-sub">not drawn under the chart</span>' in only
    both = report.render_tool_changelog({**_prep((5, "2026-11-24",
                                                  {"start": day("2026-11-20"), "given": True})),
                                         "drawn": []})
    assert "affected from 20 Nov 2026 · not drawn under the chart" in both


def test_a_bad_from_date_warns_and_falls_back_to_the_first_run_with_that_version(capsys):
    prep = report.prepare_tool_changes(
        [{"tag": "t1", "date": "2026-11-21", "note": "N.",
          "wallets": [("heidi", "1.0.8", "2026-13-45")]}], _tool_history(), "2026-11-21_22-00-00")
    assert prep["wallet"][0]["start"].isoformat() == "2026-11-21" and not prep["wallet"][0]["given"]
    assert ('tool changelog: tag t1: bad "from" date "2026-13-45" for heidi; using the first run '
            'with that version') in capsys.readouterr().err


def test_a_hidden_wallets_changelog_line_shows_in_its_runs_builds_cell_but_its_build_change_does_not():
    a = _drop_run("2026-11-23_22-00-00")
    a["wallets"] = {"heidi": {"version_name": "1.0", "version_code": "1"}}
    b = _drop_run("2026-11-24_22-00-00")
    b["wallets"] = {"heidi": {"version_name": "1.1", "version_code": "2"}}
    now = _drop_run("2026-11-25_22-00-00", heidi=False)
    now["wallets"] = b["wallets"]
    tool = report.prepare_tool_changes(
        [_change("t", "2026-11-24", [("heidi", "1.1", None)])], [a, b, now], now["run_ts"])
    out = render_run_table([a, b, now], now["run_ts"], _DROP_GROUPS, None, tool)
    assert ('<td class="rh-builds" data-label="Builds"><span class="rh-tool">Testing tool '
            'updated for Heidi 1.1 (1)</span></td>') in out


def test_a_build_change_shows_for_a_wallet_that_passed_nothing_in_that_run():
    a = _drop_run("2026-11-23_22-00-00")
    a["wallets"] = {"heidi": {"version_name": "1.0", "version_code": "1"}}
    b = _drop_run("2026-11-24_22-00-00", heidi=False)
    b["wallets"] = {"heidi": {"version_name": "1.1", "version_code": "2"}}
    now = _drop_run("2026-11-25_22-00-00")
    now["wallets"] = b["wallets"]
    out = render_run_table([a, b, now], now["run_ts"], _DROP_GROUPS, None)
    assert 'data-label="Builds">Heidi 1.1<' in out


def test_a_wallet_column_that_had_no_counted_cell_before_joined_and_is_a_trigger():
    a = _drop_run("2026-11-23_22-00-00")
    del a["cells"]["issuance"]["gataca-jwk"]
    b = _drop_run("2026-11-24_22-00-00")
    runs = report.chart_runs([a, b], b["run_ts"], _DROP_GROUPS)
    assert runs[1]["drop"]["joined"] == ["Gataca (jwk)"] and runs[0]["drop"]["joined"] == []
    sel = report.chart_selection(runs)
    assert "Gataca (jwk) joined" in sel["trig"][b["run_ts"]]
    table = render_run_table([a, b], b["run_ts"], _DROP_GROUPS, None)
    assert '<span class="rh-drop-l">Joined: Gataca (jwk)</span>' in table
    bars = report.render_bars([a, b], b["run_ts"], _DROP_GROUPS, None, detailed=True)
    assert "· joined: Gataca (jwk)" in bars


def test_version_support_is_a_placeholder_and_the_page_says_nothing_of_it():
    m = _lists_matrix()
    assert {report.version_support(w, "1.0") for w in m["wallets"]} == {"unknown"}
    assert report.version_support("heidi") == "unknown"
    assert "support" not in render_html(m, Path("."), False).lower().replace("supported", "")


def test_the_key_glyphs_are_hidden_from_screen_readers_and_names_outside_the_matrix_have_plain_hyphens():
    m = _lists_matrix()
    key = render_key(m, shown_cells(visible_layout(m)))
    assert 'aria-label' not in key and 'aria-hidden="true"' in key
    assert "\u2011" not in report.entity_labels(
        {"cells": {"issuance": {"heidi": {"sdjwt_issuer": {}}}}}, {})[("issuer", "sdjwt_issuer")]
    assert "\u2011" in display_name("sdjwt")                    # in the matrix it stays
