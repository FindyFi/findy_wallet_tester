"""Layout, grouping and numbers of the generate_report.py report."""
import pytest

from generate_report import (classify_failure, collection_tallies, device_phrase,
                             display_state, flow_step, load_agent_groups,
                             load_agent_types, row_label, stage_breakdown,
                             stat, state_counts, union_columns, visible_layout)


# --- report grouping ------------------------------------------------------------------------------
# Lives here rather than in its own file because it is the other half of the same change: providers
# now carry a "group", and the report sorts rows by it.

def test_groups_are_read_from_the_registry(tmp_path):
    registry = tmp_path / "providers.json"
    registry.write_text('{"issuers": {"hovi": {"group": "Pension demo"}, "plain": {}},'
                        ' "verifiers": {"hovi": {"group": "Pension demo"}}}')
    assert load_agent_groups(registry) == {"hovi_issuer": "Pension demo",
                                           "hovi_verifier": "Pension demo"}


def test_a_missing_registry_gives_no_groups(tmp_path):
    assert load_agent_groups(tmp_path / "missing.json") == {}


def test_a_row_missing_from_the_registry_is_kept_under_other():
    # An older run rendered today can have a provider that has since been removed.
    m = _matrix({"heidi": {"hovi_issuer": _cell("Passed"), "gone_issuer": _cell("Passed")}},
                groups={"hovi_issuer": "Pension demo"})
    layout = visible_layout(m)
    assert layout[-1]["name"] == "Other"
    assert _rows(layout[-1]) == ["gone_issuer"]


def test_a_row_drops_its_role_because_the_heading_already_says_it():
    assert row_label("authbound_issuer") == "Authbound"
    assert row_label("eudiplo_loyalty_verifier") == "EUDIPLO Loyalty"
    assert row_label("talao_pid_issuer") == "Talao PID"


_GROUPS = {"hovi_issuer": "Pension demo", "hovi_verifier": "Pension demo",
           "talao_pid_issuer": "FIDES Community"}


def test_history_is_counted_per_collection_as_passed_out_of_all():
    entry = {"cells": {
        "issuance": {"heidi": {"hovi_issuer": "Passed", "talao_pid_issuer": "Failed:rejected"},
                     "paradym": {"hovi_issuer": "Error:absent", "talao_pid_issuer": "Passed"}},
        "verification": {"heidi": {"hovi_verifier": "Passed"}},
    }}
    assert collection_tallies(entry, _GROUPS) == {"Pension demo": (2, 3), "FIDES Community": (1, 2)}


def test_failures_that_were_ours_are_left_out_of_a_collections_tally():
    # The same cells the overview keeps out of its pass and fail totals: a test setup failure, a
    # lost session, and "harness" as runs recorded before the rename call setup.
    entry = {"cells": {"issuance": {
        "heidi": {"hovi_issuer": "Passed", "talao_pid_issuer": "Failed:setup"},
        "paradym": {"hovi_issuer": "Error:lost_session", "talao_pid_issuer": "Error:harness"},
        "toppan": {"hovi_issuer": "Failed:rejected", "talao_pid_issuer": "Passed"},
    }}}
    assert collection_tallies(entry, _GROUPS) == {"Pension demo": (1, 2), "FIDES Community": (1, 1)}


def test_a_collection_missing_from_a_run_is_absent_not_zero():
    # An older run from before the FIDES providers existed: "not tested" must not read as "0/0".
    entry = {"cells": {"issuance": {"heidi": {"hovi_issuer": "Passed"}}}}
    assert collection_tallies(entry, _GROUPS) == {"Pension demo": (1, 1)}


def test_skipped_cells_are_not_counted_and_unknown_providers_go_under_other():
    entry = {"cells": {"issuance": {"heidi": {"hovi_issuer": "Skipped", "gone_issuer": "Passed"}}}}
    assert collection_tallies(entry, _GROUPS) == {"Other": (1, 1)}


# --- what the report shows ------------------------------------------------------------------------
# Rows with no pass are hidden, a wallet column with no pass in the whole run is hidden, and a
# block left with no rows disappears. Totals still count everything.

def _cell(outcome, reason=None):
    return {"outcome": outcome, "reason": reason}


def _matrix(issuance, verification=None, groups=None, types=None):
    """A matrix in collect()'s shape, from {wallet: {agent: cell}} per flow."""
    verification = verification or {}
    wallets = list(dict.fromkeys(list(issuance) + list(verification)))
    return {
        "wallets": wallets,
        "columns": [{"key": w, "wallet": w, "variant": None, "label": w.title(),
                     "no_report": False} for w in wallets],
        "issuance_agents": sorted({a for cells in issuance.values() for a in cells}),
        "verification_agents": sorted({a for cells in verification.values() for a in cells}),
        "issuance": issuance,
        "verification": verification,
        "agent_groups": groups or {},
        "agent_types": types or {},
    }


def _rows(collection):
    return [agent for block in collection["blocks"] for _, agent in block["rows"]]


def test_a_row_with_only_error_and_failed_cells_is_hidden():
    m = _matrix({"heidi": {"good_issuer": _cell("Passed"), "bad_issuer": _cell("Failed", "rejected")},
                 "hovi": {"good_issuer": _cell("Failed"), "bad_issuer": _cell("Error")}})
    [coll] = visible_layout(m)
    assert _rows(coll) == ["good_issuer"]
    # Since iter-4.2 the hidden row and the hidden column (hovi passed nothing) count nowhere.
    assert (coll["passed"], coll["total"]) == (1, 1)


def test_a_wallet_with_passes_in_one_collection_only_is_shown_in_the_other_too():
    groups = {"a_issuer": "A", "b_issuer": "B"}
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")},
                 "hovi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed")}}, groups=groups)
    a, b = visible_layout(m)
    assert (a["name"], a["columns"]) == ("A", ["heidi", "hovi"])
    assert (b["name"], b["columns"]) == ("B", ["heidi", "hovi"])
    # Hovi's failed cell in B is drawn as an ordinary cell, and counted.
    assert (b["passed"], b["total"]) == (1, 2)


def test_a_block_whose_rows_are_all_hidden_disappears():
    groups = {"x_issuer": "C", "y_issuer": "C", "y_verifier": "C"}
    types = {"x_issuer": {"name": "Loyalty", "format": "dc+sd-jwt", "vct": "loyal"},
             "y_issuer": {"name": "PID", "format": "dc+sd-jwt", "vct": "pid"},
             "y_verifier": {"name": "PID", "format": "dc+sd-jwt", "vct": "pid"}}
    m = _matrix({"heidi": {"x_issuer": _cell("Failed"), "y_issuer": _cell("Passed")}},
                {"heidi": {"y_verifier": _cell("Passed")}}, groups=groups, types=types)
    [coll] = visible_layout(m)
    assert [b["title"] for b in coll["blocks"]] == ["PID"]
    assert coll["blocks"][0]["caption"] == "dc+sd-jwt · pid"
    # Issuers before verifiers within a type.
    assert _rows(coll) == ["y_issuer", "y_verifier"]


def test_a_collection_with_no_passes_has_no_table_and_counts_nothing():
    m = _matrix({"heidi": {"a_issuer": _cell("Failed")}}, groups={"a_issuer": "A"})
    [coll] = visible_layout(m)
    assert coll["blocks"] == [] and coll["columns"] == [] and coll["total"] == 0


def test_types_with_both_sides_come_first_then_issuer_only_then_verifier_only():
    types = {f"{n}_{r}": {"name": n.upper(), "format": "f", "vct": n}
             for n, r in (("b", "issuer"), ("b", "verifier"), ("a", "issuer"), ("c", "verifier"))}
    groups = {row: "G" for row in types}
    m = _matrix({"w": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")}},
                {"w": {"b_verifier": _cell("Passed"), "c_verifier": _cell("Passed")}},
                groups=groups, types=types)
    [coll] = visible_layout(m)
    assert [b["title"] for b in coll["blocks"]] == ["B", "A", "C"]


def test_timeouts_setup_failures_and_errors_are_inconclusive():
    assert display_state(_cell("Passed")) == "pass"
    assert display_state(_cell("Failed", "rejected")) == "fail"
    assert display_state(_cell("Failed")) == "fail"
    assert display_state(_cell("Failed", "processing")) == "incon"
    assert display_state(_cell("Failed", "setup")) == "incon"
    assert display_state(_cell("Failed", "lost_session")) == "incon"
    assert display_state(_cell("Failed", "crashed")) == "fail"
    assert display_state(_cell("Error")) == "incon"
    assert display_state(None) == "none"


def test_credential_types_are_read_from_the_registry(tmp_path):
    registry = tmp_path / "providers.json"
    registry.write_text('{"issuers": {"t": {"credential_type": {"name": "PID", "format": "mso_mdoc",'
                        ' "doctype": "eu.pid"}}, "plain": {}}, "verifiers": {}}')
    assert load_agent_types(registry) == {"t_issuer": {"name": "PID", "format": "mso_mdoc",
                                                       "doctype": "eu.pid"}}


# --- numbers, ranking and the flow line ----------------------------------------------------------

def test_stat_puts_the_rounded_percentage_before_the_fraction():
    assert stat(54, 176) == ('<span class="stat"><span class="pct">31%</span> '
                             '<span class="frac">54/176</span></span>')


def test_stat_rounds_half_up_not_to_even():
    assert "13%" in stat(1, 8)  # 12.5%


def test_stat_shows_zero_passes_as_zero_percent():
    out = stat(0, 10)
    assert "0%" in out and "0/10" in out


def test_stat_without_pct_or_without_a_total_is_the_bare_fraction():
    assert stat(8, 10, pct=False) == '<span class="stat"><span class="frac">8/10</span></span>'
    assert "%" not in stat(0, 0)


def test_a_wallet_shown_in_one_collection_keeps_its_column_in_every_collection():
    # Hiding is decided over the whole run (user rule 2026-11-26): no column per collection.
    groups = {"a_issuer": "A", "b_issuer": "B"}
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed")},
                 "hovi": {"a_issuer": _cell("Failed"), "b_issuer": _cell("Passed")},
                 "ghost": {"a_issuer": _cell("Failed"), "b_issuer": _cell("Error")}}, groups=groups)
    layout = visible_layout(m)
    assert union_columns(m, layout) == ["heidi", "hovi"]
    a, b = layout
    assert a["columns"] == b["columns"] == ["heidi", "hovi"]


def _stage_cell(outcome, reason, stage):
    return {"outcome": outcome, "reason": reason, "stage": stage}


@pytest.mark.parametrize("cell,suite,step", [
    (("open", "rejected"), "issuance", "present"),
    (("present", "processing"), "issuance", "accept"),
    (("present", "no_match"), "verification", "match"),
    (("match", "no_match"), "verification", "match"),
    (("match", "rejected"), "verification", "accept"),
    (("", "unroutable"), "verification", "deliver"),
    (("", "setup"), "issuance", None),
    (("deliver", "setup"), "issuance", None),
    (("present", "lost_session"), "verification", None),
    (("present", "crashed"), "issuance", "accept"),
    (("present", None), "issuance", "accept"),
    (("match", "rejected"), "issuance", "accept"),
    (("keep", "rejected"), "issuance", "keep"),
])
def test_a_cell_stops_one_step_after_the_furthest_step_it_reached(cell, suite, step):
    stage, reason = cell
    assert flow_step(_stage_cell("Failed", reason, stage), suite) == step


# A PIN-login failure raised as "[setup]" sits under a selenium TimeoutException in the chain.
_PIN_LOG = """
E   selenium.common.exceptions.TimeoutException: Message:
E   RuntimeError: PIN login failed — check 'pin' in config, or set skip_if_done=false to auto-reset (id.paradym.wallet)
E   base.outcome.FlowFailure: [setup] PIN login failed — check 'pin' in config, or set skip_if_done=false to auto-reset (id.paradym.wallet)
"""


def test_a_pin_login_failure_under_a_timeout_is_setup_not_processing():
    category, detail = classify_failure(_PIN_LOG)
    assert category == "setup"
    assert detail.startswith("PIN login failed")


def test_an_emulator_is_named_as_one_and_a_phone_by_its_model():
    assert device_phrase({"device_name": "sdk_gphone64_arm64", "platform": "Android",
                          "platform_version": "13"}) == "Emulator \u00b7 Android 13"
    assert device_phrase({"device_name": "moto g24", "platform_version": "14"}) == \
        "Phone (moto g24) \u00b7 Android 14"


def test_the_stage_breakdown_places_failures_and_counts_passes_and_off_flow_cells():
    m = _matrix({"heidi": {"a_issuer": _stage_cell("Failed", "rejected", "open"),
                           "b_issuer": _stage_cell("Failed", "setup", ""),
                           "c_issuer": _stage_cell("Passed", None, "keep")}})
    data = stage_breakdown(m)["issuance"]
    assert data["stages"]["present"]["n"] == 1
    assert data["off_flow"] == 1
    assert data["done"] == 1


def test_framework_failures_are_shown_but_left_out_of_the_page_counts():
    # hovi passes every row, so heidi's cells are all drawn (iter-4.2: only drawn cells count).
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Error", "setup"),
                           "c_issuer": _cell("Failed", "lost_session"),
                           "d_issuer": _cell("Failed", "processing")},
                 "hovi": {a: _cell("Passed") for a in ("a_issuer", "b_issuer", "c_issuer",
                                                        "d_issuer")}})
    assert state_counts(m) == {"pass": 5, "fail": 0, "incon": 1}
    assert display_state(m["issuance"]["heidi"]["b_issuer"]) == "incon"
    # Off the flow line, but still accounted for under it.
    assert stage_breakdown(m)["issuance"]["off_flow"] == 2
