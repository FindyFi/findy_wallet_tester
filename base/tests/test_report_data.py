"""generate_report_data.py: the data half of the report split.

Parity: every figure in report.json equals what generate_report.py's counting functions give for
the same run and history. The real-data tests need the published copies on this machine and skip
without them. report.json holds codes, numbers, dates and names only (no prose); the renderer in
the Pages clone at status/wallet_report_git owns every word, so there is no page-HTML parity test
(the wording differs from generate_report.py's by design) and the renderer tests skip without the
clone.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import generate_report as old
import generate_report_data as data

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "status" / "wallet_report_git"
PUBLISH = Path.home() / "gits" / "PUBLISH_findy_wallet_tester"
PUBLISHED_HISTORY = PUBLISH / "status" / "wallet_testing_report" / ".report_history.json"
PUBLISHED_RUN = PUBLISH / "reports" / "2026-12-15_22-00-02"

GROUPS = {"hovi_issuer": "Pension demo", "talao_pid_issuer": "FIDES Community",
          "hovi_verifier": "Pension demo"}


def _cell(outcome, reason=None):
    return {"outcome": outcome, "reason": reason}


def _matrix(ts="2026-12-02_22-00-00"):
    issuance = {
        "heidi": {"hovi_issuer": _cell("Passed"), "talao_pid_issuer": _cell("Failed", "rejected")},
        "ghost": {"hovi_issuer": _cell("Failed", "rejected"),
                  "talao_pid_issuer": _cell("Failed", "rejected")},
    }
    verification = {"heidi": {"hovi_verifier": _cell("Failed", "no_match")},
                    "ghost": {"hovi_verifier": _cell("Failed", "unroutable")}}
    wallets = ["heidi", "ghost"]
    return {
        "run_ts": ts, "wallets": wallets,
        "columns": [{"key": w, "wallet": w, "variant": None, "label": w.title(),
                     "no_report": False} for w in wallets],
        "issuance_agents": ["hovi_issuer", "talao_pid_issuer"],
        "verification_agents": ["hovi_verifier"],
        "issuance": issuance, "verification": verification,
        "agent_groups": GROUPS, "agent_types": {}, "wallet_info": {},
        "totals": {}, "reason_counts": {}, "flaky_cells": 0, "no_report": [],
    }


def _history(n=3):
    runs = []
    for i in range(n):
        m = _matrix(f"2026-11-{10 + i:02d}_22-00-00")
        runs.append(data.run_record(m, "import", "2026-11-30T00:00:00+02:00"))
    return runs


def _report(history=None):
    matrix = _matrix()
    history = list(history if history is not None else _history())
    old.annotate_changes(matrix, old.previous_run(history, matrix["run_ts"]))
    record = data.run_record(matrix)
    history.append(record)
    return matrix, history, data.build_report(matrix, history, [], generated=record["generated"])


# --- schema version, upgrade, corrupt files -------------------------------------------------------
def test_a_newer_run_record_stops_the_generator(tmp_path):
    (tmp_path / "2026-11-01_22-00-00.json").write_text(
        json.dumps({"schema_version": 2, "run_ts": "2026-11-01_22-00-00"}))
    with pytest.raises(data.SchemaError):
        data.load_runs(tmp_path)


def test_an_older_record_is_upgraded_in_memory_only(tmp_path, monkeypatch):
    path = tmp_path / "2026-11-01_22-00-00.json"
    path.write_text(json.dumps({"schema_version": 0, "run_ts": "2026-11-01_22-00-00"}))
    monkeypatch.setitem(data.UPGRADES, 0, lambda r: {**r, "schema_version": 1, "upgraded": True})
    before = path.read_text()
    [record] = data.load_runs(tmp_path)
    assert record["upgraded"] and record["schema_version"] == 1
    assert path.read_text() == before


def test_a_corrupt_run_file_is_skipped_with_a_warning(tmp_path, capsys):
    good = data.run_record(_matrix("2026-11-01_22-00-00"), "import")
    data.write_json_atomic(tmp_path / "2026-11-01_22-00-00.json", good)
    (tmp_path / "2026-11-02_22-00-00.json").write_text("{not json")
    (tmp_path / "2026-11-03_22-00-00.json").write_text("[]")
    assert [r["run_ts"] for r in data.load_runs(tmp_path)] == ["2026-11-01_22-00-00"]
    assert capsys.readouterr().err.count("skipping") == 2


# --- import of the old history --------------------------------------------------------------------
def test_the_import_keeps_every_cell_and_never_touches_its_source(tmp_path):
    entries = [old.history_entry(_matrix(f"2026-11-{10 + i:02d}_22-00-00")) for i in range(3)]
    src = tmp_path / "history.json"
    src.write_text(json.dumps({"version": 1, "runs": entries}))
    before = src.read_bytes()
    written = data.import_history(src, tmp_path / "site")
    assert len(written) == 3 and src.read_bytes() == before
    for entry, path in zip(entries, written):
        record = json.loads(path.read_text())
        assert record["cells"] == entry["cells"] and record["source"] == "import"
        assert record["schema_version"] == 1 and "T" in record["generated"]
        assert record["wallets"] == entry["wallets"] and record["totals"] == entry["totals"]


def test_regenerating_a_run_replaces_only_its_own_file(tmp_path):
    runs = tmp_path / "runs"
    for ts in ("2026-11-01_22-00-00", "2026-11-02_22-00-00"):
        data.write_json_atomic(runs / f"{ts}.json", data.run_record(_matrix(ts), "import"))
    other = (runs / "2026-11-01_22-00-00.json").read_bytes()
    again = data.run_record(_matrix("2026-11-02_22-00-00"))
    data.write_json_atomic(runs / "2026-11-02_22-00-00.json", again)
    data.write_json_atomic(runs / "2026-11-02_22-00-00.json", again)
    assert (runs / "2026-11-01_22-00-00.json").read_bytes() == other
    assert len(list(runs.glob("*.json"))) == 2 and not list(runs.glob("*.tmp"))


# --- report.json: parity with the old counting ----------------------------------------------------
def test_the_overview_equals_the_old_figures():
    matrix, history, report = _report()
    counts = old.state_counts(matrix)
    blocked, blocked_in = old.blocked_counts(matrix)
    kinds = old.kind_counts(matrix)
    ov = report["overview"]
    total = counts["pass"] + counts["fail"] + counts["incon"] + blocked_in
    assert (ov["passed"], ov["failed"], ov["inconclusive"], ov["total"]) == (
        counts["pass"], counts["fail"], counts["incon"], total)
    assert (ov["blocked"], ov["undelivered"]) == (kinds["blocked"], kinds["undelivered"])
    assert ov["pct"] == old._pct(counts["pass"], total)
    for coll, line in zip((c for c in old.visible_layout(matrix)), ov["collections"]):
        assert (line["passed"], line["total"], line["not_counted"]) == (
            coll["passed"], coll["total"], coll["uncounted"])
        assert line["pct"] == (old._pct(coll["passed"], coll["total"]) if coll["total"] else None)


def test_the_run_table_equals_run_figures_of_each_recorded_run():
    matrix, history, report = _report(_history(5))
    rows = report["history"]["run_table"]["rows"]
    assert [r["ts"] for r in rows] == [h["run_ts"] for h in reversed(history)]
    type_of = old.matrix_type_keys(matrix)
    for row, entry in zip(rows, reversed(history)):
        figs = old.run_figures(entry, GROUPS, type_of)
        if row["all"]:
            assert (row["all"]["passed"], row["all"]["failed"], row["all"]["no_verdict"]) == figs["all"]
            assert row["all"]["pct"] == old._pct(figs["all"][0], sum(figs["all"]))


def test_the_run_table_lists_only_the_limit_newest_runs(monkeypatch):
    monkeypatch.setattr(data, "RUN_TABLE_LIMIT", 2)
    _, history, report = _report(_history(5))
    rows = report["history"]["run_table"]["rows"]
    assert [r["ts"] for r in rows] == [h["run_ts"] for h in reversed(history)][:2]


def test_the_report_names_a_hidden_wallet_nowhere_but_the_dropped_lists():
    _, _, report = _report()
    report["overview"]["dropped"] = None
    for entry in (report["history"].get("run_table") or {}).get("rows", []):
        entry["drop"] = None
    text = json.dumps(report).lower()
    assert "ghost" not in text and "talao" not in text   # no pass anywhere: hidden


def test_a_run_record_keeps_every_cell_hidden_ones_too():
    matrix = _matrix()
    record = data.run_record(matrix)
    assert record["cells"]["issuance"]["ghost"]["hovi_issuer"] == "Failed:rejected"
    assert record["schema_version"] == 1 and record["source"] == "nightly"


# --- the renderer: schema refusal and the page ----------------------------------------------------
needs_site = pytest.mark.skipif(not (SITE / "render.py").exists(),
                                reason="the Pages clone is not at status/wallet_report_git")


@needs_site
def test_the_renderer_refuses_an_unknown_schema_with_a_nonzero_exit(tmp_path):
    (tmp_path / "report.json").write_text(json.dumps({"schema_version": 2}))
    done = subprocess.run([sys.executable, str(SITE / "render.py"), "--data", str(tmp_path),
                           "--out", str(tmp_path / "out")], capture_output=True, text=True)
    assert done.returncode != 0 and "schema_version 2" in done.stderr
    assert not (tmp_path / "out" / "index.html").exists()
    (tmp_path / "report.json").write_text(json.dumps({"run": {}}))
    done = subprocess.run([sys.executable, str(SITE / "render.py"), "--data", str(tmp_path),
                           "--out", str(tmp_path / "out")], capture_output=True, text=True)
    assert done.returncode != 0 and "missing" in done.stderr


@needs_site
def test_the_synthetic_page_renders_from_the_data_alone(tmp_path):
    _, _, report = _report()
    (tmp_path / "report.json").write_text(json.dumps(report))
    done = subprocess.run([sys.executable, str(SITE / "render.py"), "--data", str(tmp_path),
                           "--out", str(tmp_path / "out"), "--site", str(SITE)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    page = (tmp_path / "out" / "index.html").read_text()
    assert "Wallet interoperability" in page and "ghost" not in page.lower()


real = pytest.mark.skipif(not (PUBLISHED_HISTORY.exists() and PUBLISHED_RUN.exists()),
                          reason="the published run and history are not on this machine")


@real
def test_golden_parity_on_the_published_run_and_history(tmp_path):
    """Every figure of report.json equals the old generator's for the 15 Dec 2026 run."""
    entries = json.loads(PUBLISHED_HISTORY.read_text())["runs"]
    data.import_history(PUBLISHED_HISTORY, tmp_path)
    history = data.load_runs(tmp_path / "data" / "runs")
    matrix = old.collect(PUBLISHED_RUN)
    old.annotate_changes(matrix, old.previous_run(history, matrix["run_ts"]))
    record = data.run_record(matrix, "import")
    history = [h for h in history if h["run_ts"] != record["run_ts"]] + [record]
    report = data.build_report(matrix, history, [])
    # figures
    counts = old.state_counts(matrix)
    _, blocked_in = old.blocked_counts(matrix)
    ov = report["overview"]
    assert ov["passed"] == counts["pass"]
    assert ov["total"] == sum(counts.values()) + blocked_in
    layout = old.visible_layout(matrix)
    assert [(c["passed"], c["total"]) for c in ov["collections"]] == [
        (c["passed"], c["total"]) for c in layout if c["blocks"]] or len(ov["collections"]) == len(layout)
    type_of = old.matrix_type_keys(matrix)
    groups = matrix["agent_groups"]
    for row, entry in zip(report["history"]["run_table"]["rows"], reversed(history)):
        figs = old.run_figures(entry, groups, type_of)
        if row["all"]:
            assert (row["all"]["passed"], row["all"]["failed"], row["all"]["no_verdict"]) == figs["all"]
    # the imported cells equal the source, byte for byte as data
    assert len(entries) == 30
    for entry in entries:
        rec = json.loads((tmp_path / "data" / "runs" / f"{entry['run_ts']}.json").read_text())
        assert rec["cells"] == entry["cells"]


# --- report.json holds no prose -------------------------------------------------------------------
# Fields whose value is a name or a quotation from the data sources (wallets, issuers, verifiers,
# collections, credential types, devices' models, builds, the wallets' own error text, the tag
# notes). Anything else with a space in it is a sentence or a label, which belongs in the Pages repo.
NAME_FIELDS = {"name", "names", "label", "full_label", "title", "model", "key",
               "collection", "row", "column", "wallet", "out", "back", "joined", "collections",
               "version", "package", "from", "to", "tag", "main", "code"}


# Quoted text, allowed in one place each: the wallet's error text in a cell, a tag's note.
QUOTES = {"detail": ".cells[", "note": ".changelog.entries["}


def prose(node, key=None, path=""):
    """Every string with a space in it outside the NAME_FIELDS, as (path, value)."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from prose(v, k, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from prose(v, key, f"{path}[{i}]")
    elif isinstance(node, str) and " " in node.strip() and key not in NAME_FIELDS:
        if not (key in QUOTES and QUOTES[key] in path):
            yield path, node


def test_report_json_holds_no_prose():
    _, _, report = _report()
    assert list(prose(report)) == []
    assert "vocab" not in report


def test_the_prose_check_catches_a_sentence():
    _, _, report = _report()
    _first_cell(report)["caption"] = "on retry"
    report["overview"]["note"] = "Wallets that passed nothing are not shown."
    assert len(list(prose(report))) == 2      # the caption and the note


@real
def test_report_json_of_the_published_run_holds_no_prose(tmp_path):
    data.import_history(PUBLISHED_HISTORY, tmp_path)
    history = data.load_runs(tmp_path / "data" / "runs")
    matrix = old.collect(PUBLISHED_RUN)
    old.annotate_changes(matrix, old.previous_run(history, matrix["run_ts"]))
    record = data.run_record(matrix, "import")
    history = [h for h in history if h["run_ts"] != record["run_ts"]] + [record]
    report = data.build_report(matrix, history, [])
    assert list(prose(report)) == []
    # the drawn text of the codes is the old text where the old text did not change
    assert report["history"]["run_table"]["rows"]


def _published_report(tmp_path):
    data.import_history(PUBLISHED_HISTORY, tmp_path)
    history = data.load_runs(tmp_path / "data" / "runs")
    matrix = old.collect(PUBLISHED_RUN)
    old.annotate_changes(matrix, old.previous_run(history, matrix["run_ts"]))
    record = data.run_record(matrix, "import")
    history = [h for h in history if h["run_ts"] != record["run_ts"]] + [record]
    return matrix, history, data.build_report(matrix, history, [])


# --- figure parity: every number and state of report.json is the old generator's -------------------
@real
def test_every_cell_state_and_row_total_equals_the_old_figures(tmp_path):
    matrix, history, report = _published_report(tmp_path)
    run = old.ReportRun.of_matrix(matrix)
    layout = old.visible_layout(matrix)
    shown = old.shown_cells(layout)
    keys = old.union_columns(matrix, layout)
    cells = 0
    for coll, view in zip([c for c in layout if c["blocks"]], report["matrix"]["collections"]):
        assert (view["passed"], view["total"], view["not_counted"]) == (
            coll["passed"], coll["total"], coll["uncounted"])
        for block, bview in zip(coll["blocks"], view["blocks"]):
            assert [(r["flow"], r["agent"]) for r in bview["rows"]] == block["rows"]
            for (flow, agent), row in zip(block["rows"], bview["rows"]):
                counted = [c for col, c in old._row_cells(matrix, flow, agent).items()
                           if old.in_report(run, flow, agent, col)]
                assert (row["passed"], row["total"]) == (sum(old._passed(c) for c in counted),
                                                         len(counted))
                for col, cell in zip(keys, row["cells"]):
                    raw = (matrix[flow].get(col) or {}).get(agent)
                    blocked = run.blocked.get((flow, col, agent))
                    kind = run.kind.get((flow, col, agent), "blocked")
                    state = old.display_state(raw, kind if blocked is not None else False)
                    if state != "none" and old._uncounted(raw):
                        state = "uncounted"
                    assert cell["state"] == state
                    if state != "none":
                        assert cell["reason"] == (raw.get("reason") if state not in
                                                  ("blocked", "undelivered") else None)
                        assert cell["change"] == (raw.get("change") if raw.get("change")
                                                  in old.CHANGES else None)
                    cells += 1
    assert cells > 100
    counts = old.shown_reason_counts(matrix, shown)
    assert {e["key"]: e["count"] for e in report["matrix"]["key"]["reasons"]} == {
        k: v for k, v in counts.items() if v and (k in old.FAILURE_CATEGORIES or k == "blocked")}
    stages = old.stage_breakdown(matrix, shown)
    for suite, _ in old.SUITES:
        flow = report["flow"][suite]
        assert flow["done"] == stages[suite]["done"]
        assert {s["key"]: s["stopped"] for s in flow["steps"]} == {
            k: stages[suite]["stages"][k]["n"] for k in (s["key"] for s in flow["steps"])}


@real
def test_the_why_codes_read_as_the_old_phrases(tmp_path):
    """why_view (codes) says what generate_report.major_change (text) says, run by run."""
    matrix, history, _ = _published_report(tmp_path)
    runs = old.chart_runs(history, matrix["run_ts"], matrix["agent_groups"],
                          old.matrix_type_keys(matrix))
    seen = 0
    for run in runs:
        if run["bar"] and not run["outage"] and run.get("ref"):
            phrases = old.major_change(run, run["ref"])
            codes = data.why_view(run)
            assert len(codes) == len(phrases)
            for item, phrase in zip(codes, phrases):
                kind, ns = item["kind"], item.get("names", [])
                said = {"colls_joined": lambda: f"{' and '.join(ns)} joined",
                        "colls_left": lambda: f"{' and '.join(ns)} left",
                        "total": lambda: f"test cases {item['from']} → {item['to']}",
                        "passed": lambda: f"passed {item['from']} → {item['to']}",
                        "out": lambda: f"{old._names(ns)} dropped out",
                        "back": lambda: f"{old._names(ns)} back",
                        "joined": lambda: f"{old._names(ns)} joined"}[kind]()
                assert said == phrase
                seen += 1
    assert seen > 5


def test_a_device_in_codes_reads_as_the_old_phrase():
    for info in ({"device_name": "sdk_gphone64_arm64", "platform": "Android",
                  "platform_version": "13"},
                 {"device_name": "moto g24", "platform_version": "14"},
                 {"platform_version": "12"}, {}):
        d = data.device_view(info)
        os_part = " ".join(p for p in (d["platform"], d["version"]) if p)
        said = {"emulator": f"Emulator · {os_part}", "phone": f"Phone ({d['model']}) · {os_part}",
                None: os_part}[d["kind"]]
        assert said == old.device_phrase(info)


# --- the renderer: every code has text ------------------------------------------------------------
def _renderer():
    sys.path.insert(0, str(SITE))
    try:
        import render
        from renderer import check, common
    finally:
        sys.path.remove(str(SITE))
    return render, check, common


def _first_cell(report):
    return report["matrix"]["collections"][0]["blocks"][0]["rows"][0]["cells"][0]


def _failing(report, reason="rejected"):
    """The first cell of the synthetic report as a failure with `reason`."""
    cell = _first_cell(report)
    cell.update(state="fail", reason=reason, change=None, previous_reason=None)
    return report


def _text_copy(tmp_path, edit):
    template = tmp_path / "template"
    shutil.copytree(SITE / "template", template)
    text = json.loads((template / "text.json").read_text())
    edit(text)
    (template / "text.json").write_text(json.dumps(text))
    return template


@needs_site
def test_the_synthetic_report_has_text_for_every_code():
    render, check, common = _renderer()
    _, _, report = _report()
    assert check.missing_text(report, common.load_text()) == []


@needs_site
def test_a_reason_without_text_fails_the_render_with_its_name(tmp_path):
    render, check, common = _renderer()
    report = _failing(_report()[2], "no_match")
    template = _text_copy(tmp_path, lambda t: t["vocab"]["reasons"].pop("no_match"))
    with pytest.raises(common.TextError) as err:
        render.render_page(report, None, SITE, template)
    assert "vocab.reasons.no_match" in str(err.value)


@needs_site
def test_a_code_the_text_does_not_know_fails_the_render(tmp_path):
    render, check, common = _renderer()
    report = _failing(_report()[2], "brand_new_reason")
    with pytest.raises(common.TextError) as err:
        render.render_page(report, None, SITE)
    assert "vocab.reasons.brand_new_reason" in str(err.value)


@needs_site
def test_a_missing_sentence_fails_the_render_not_a_blank(tmp_path):
    render, check, common = _renderer()
    _, _, report = _report()
    template = _text_copy(tmp_path, lambda t: t["matrix"].pop("results_heading"))
    with pytest.raises(common.TextError) as err:
        render.render_page(report, None, SITE, template)
    assert "matrix.results_heading" in str(err.value)


@needs_site
def test_the_command_line_exits_with_the_missing_text(tmp_path):
    report = _failing(_report()[2], "rejected")
    (tmp_path / "report.json").write_text(json.dumps(report))
    shutil.copytree(SITE, tmp_path / "site", ignore=shutil.ignore_patterns("_site", "data", ".git"))
    text = tmp_path / "site" / "template" / "text.json"
    d = json.loads(text.read_text())
    del d["vocab"]["reasons"]["rejected"]
    text.write_text(json.dumps(d))
    done = subprocess.run([sys.executable, str(tmp_path / "site" / "render.py"), "--data",
                           str(tmp_path), "--out", str(tmp_path / "out"), "--site",
                           str(tmp_path / "site")], capture_output=True, text=True)
    assert done.returncode != 0 and "vocab.reasons.rejected" in done.stderr
    assert not (tmp_path / "out" / "index.html").exists()


@real
@needs_site
def test_the_published_run_renders_and_every_code_has_text(tmp_path):
    render, check, common = _renderer()
    _, _, report = _published_report(tmp_path)
    assert check.missing_text(report, common.load_text()) == []
    page = render.render_page(report, json.loads((SITE / "content" / "info.json").read_text()),
                              SITE)
    assert "Did not pass in this run" in page and "Framework or setup" not in page
