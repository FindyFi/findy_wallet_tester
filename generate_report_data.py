#!/usr/bin/env python3
"""Generate the wallet interop report's data, not its page.

This is the data half of the report split (plan: .agent_memory/architect/plan-data-model.md).
It reads a test run directory, counts everything the page shows, and writes

  <data>/report.json          the view of the current run: every figure already counted
  <data>/runs/<run_ts>.json   one record per run (the history), append-only

The page itself is built from these files by the renderer in the Pages repo
(FindyFi/wallet_testing_report: render.py + template/). The renderer formats and lays out; it
never counts. Every rule about what counts (hiding, Blocked, not counted, outages, which runs the
chart shows) stays here, in the tested code, and is imported from generate_report.py so there is
one place for it.

report.json holds codes, numbers, dates and names only: no sentence, label, tooltip or
preformatted text. All wording lives in the Pages repo (template/text.json), which the renderer
fills from the codes. Names (wallets, issuers, verifiers, collections, credential types), the
wallets' own error text (`detail`) and the tag notes of the changelog come from the data sources
and pass through as they are.

Usage:
    # Safe by default: writes only to status/data/ (gitignored) and reads the history read-only.
    python generate_report_data.py reports/<run> --history-from ~/gits/wallet_testing_report/data/runs
    python generate_report_data.py reports/<run> --no-history
    # Into a clone of the Pages repo (writes <site>/data/report.json and <site>/data/runs/<ts>.json):
    python generate_report_data.py reports/<run> --site ~/gits/wallet_testing_report
    # One-off: split the old .report_history.json into per-run records:
    python generate_report_data.py --import-history .report_history.json --site <clone>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

import generate_report as old
from generate_report import (
    CHANGES,
    FAILURE_CATEGORIES,
    FLOW_STAGES,
    MAJOR_PASSES,
    NOTE_LANES,
    NOTE_PX,
    OFF_FLOW_REASONS,
    OTHER,
    ReportRun,
    SUITES,
    TREND_ALL,
    _all_cells,
    _moved,
    _passed,
    _pct,
    _row_cells,
    _slot_days,
    _uncounted,
    annotate_changes,
    bar_step,
    blocked_counts,
    chart_selection,
    collect,
    display_name,
    drawn,
    history_entry,
    in_report,
    is_outage,
    kind_counts,
    load_agent_groups,
    load_agent_types,
    load_tool_changes,
    matrix_type_keys,
    prepare_tool_changes,
    previous_run,
    resolve_run_dir,
    row_label,
    run_error_share,
    shown_cells,
    shown_reason_counts,
    slugify,
    stage_applies,
    state_counts,
    tool_pos,
    union_columns,
    version_label,
    version_support,
    visible_layout,
)

SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = REPO_ROOT / "status" / "data"
RUN_TABLE_LIMIT = 30          # plan Q3 (defaulted): the run table lists the last 30 runs


class SchemaError(Exception):
    """A data file the generator cannot read (a version newer than this code knows)."""


# ---------------------------------------------------------------------------
# Run records: data/runs/<run_ts>.json
# ---------------------------------------------------------------------------

# One function per step: UPGRADES[n](record) turns a version-n record into a version n+1 record.
# Empty while there is one version. A record is upgraded in memory only; files are never rewritten.
UPGRADES: dict = {}


def upgrade_record(record: dict) -> dict:
    """The record at the current SCHEMA_VERSION. Refuses a newer one (SchemaError)."""
    version = record.get("schema_version")
    if not isinstance(version, int):
        raise SchemaError("run record has no schema_version")
    if version > SCHEMA_VERSION:
        raise SchemaError(f"run record is schema_version {version}; this generator "
                          f"supports up to {SCHEMA_VERSION}")
    while version < SCHEMA_VERSION:
        record = UPGRADES[version](record)
        version = record["schema_version"]
    return record


def write_json_atomic(path: Path, data) -> None:
    """Write JSON to a temporary file in the same directory, then rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_runs(runs_dir: Optional[Path]) -> list:
    """Every readable record in `runs_dir`, oldest first, upgraded to the current version.

    A file that cannot be read (bad JSON, no run_ts, wrong shape) is skipped with a warning on
    stderr, as the old history file's `.corrupt` set-aside did for the whole file; it damages one
    run, not the record. A record with a newer schema_version stops the generator (SchemaError),
    rather than rewriting history it does not understand."""
    if runs_dir is None or not Path(runs_dir).is_dir():
        return []
    out = []
    for path in sorted(Path(runs_dir).glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or not record.get("run_ts"):
                raise ValueError("not a run record")
        except (OSError, ValueError) as exc:
            print(f"warning: skipping unreadable run record {path.name}: {exc}", file=sys.stderr)
            continue
        out.append(upgrade_record(record))
    return sorted(out, key=lambda r: str(r["run_ts"]))


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def iso_from_old(stamp: str) -> str:
    """The old history's "2026-12-03 23:09:21" as ISO. Unparseable stamps pass through."""
    try:
        return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").astimezone().isoformat(
            timespec="seconds")
    except (TypeError, ValueError):
        return stamp


def run_record(matrix: dict, source: str = "nightly", generated: Optional[str] = None) -> dict:
    """The record of the run in `matrix` (plan 2.3): today's history entry plus schema_version,
    source and outage. Raw cells, not figures."""
    entry = history_entry(matrix)
    errors, ran = run_error_share(ReportRun.of_matrix(matrix))
    record = {"schema_version": SCHEMA_VERSION, "run_ts": entry["run_ts"],
              "generated": generated or iso_now(), "source": source}
    record.update({k: v for k, v in entry.items() if k not in ("run_ts", "generated")})
    record["outage"] = {"errors": errors, "ran": ran} if is_outage(errors, ran) else None
    return record


def import_history(history_file: Path, site: Path) -> list:
    """Split an old .report_history.json into data/runs/<run_ts>.json files, `source: "import"`.
    Cells and everything else stay as they are; only schema_version and source are added and
    `generated` becomes ISO. The source file is only read. Returns the paths written."""
    data = json.loads(Path(history_file).read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise SchemaError(f"history file is version {data.get('version')}; expected 1")
    written = []
    for entry in data.get("runs") or []:
        record = {"schema_version": SCHEMA_VERSION, "run_ts": entry["run_ts"],
                  "generated": iso_from_old(entry.get("generated")), "source": "import"}
        record.update({k: v for k, v in entry.items() if k not in ("run_ts", "generated")})
        path = Path(site) / "data" / "runs" / f"{entry['run_ts']}.json"
        write_json_atomic(path, record)
        written.append(path)
    return written


# ---------------------------------------------------------------------------
# The view: report.json
# ---------------------------------------------------------------------------

MATRIX_SHAPE = """The view of the overview, the results matrix, the devices note, the flow line and the
"Since the run of ..." block: the numbers and decisions the page shows, as JSON-able dicts.

Each `*_view()` below is pure (matrix and history in, dict out) and returns what the old
`render_status`, `_collection_body`, `render_key`, `devices_note`, `render_flow_line`,
`_change_sentences` and `_moves` computed while drawing. The renderer (Pages repo,
renderer/matrix.py) turns the codes into wording (template/text.json) and lays them out. The
counting rules stay in generate_report.py and are imported from there. Nothing below is a
sentence: states, reasons, stages, changes and flows are codes, devices and builds are parts.

`matrix_parts(matrix, layout, shown, earlier, history)` returns the top-level keys
overview, matrix, devices, flow, changes. Shape, field by field:

overview (without "dropped", which the history part adds)
  passed, failed, inconclusive, errors  by verdict (verdict(): pass / fail / incon / error) over the cells in_total()
                           counts, so hidden issuer / verifier rows count too (not hidden wallets)
  total, pct               total = passed + failed + inconclusive + errors; pct None without one
  inconclusive             the Inconclusive verdict: Blocked cells (no credential to present)
  breakdown                {"fail": {failed, time_limit, undelivered}, "incon": {blocked},
                           "error": {setup, unclassified}}: the finer states under each verdict
  blocked, undelivered, setup  Blocked / Not delivered / setup-stop cells among the counted ones
  not_counted              drawn cells the testing side stopped (each also among the errors)
  purposes                 [{key, passed, failed, inconclusive, errors, total, pct}] per purpose
  outage                   None or {errors, ran}
  collections              one per collection of the run: {key, name, anchor (None when it has
                           no shown rows), has_rows, passed, failed, errors, total (in_total), pct
                           (None without a total), not_counted}
  version_support          None (placeholder)

matrix
  empty     None, "no_tests" (the run has no issuance or verification test) or "no_pass" (no
            wallet passed anything); then columns/purposes are empty
  columns   [{key, wallet, label, name, variant, icon, build, support, tip}]
              icon    {candidates, initials, hue}
              build   None or {main, code}: version name and build number, each None if unknown
              device  {kind: "emulator" | "phone" | None, model (phone only), platform, version}
              tip     {label, no_report, build (as above or None), package, device (as above
                      or None), updated ({from, to} or None), update_available}
  purposes  [{key (purpose code; "other" for untyped rows), anchor, passed, total, pct, inconclusive, errors,
               not_counted, types: [{key ("<name>/<family>" or "untyped"), name (credential type
               name; None untyped), format (family code "sd-jwt" | "mdoc" | raw), ids
               ([[format, vct|doctype], ...]), roles: [{role ("issuer" | "verifier"),
               rows: [{flow, agent, label, full_label, icon, cells}]}]}]
              (no per-row passed / total since 2026-12-17: the page has no Passed column)
              cells: one per column, same order. A cell is {state} for "none", else
                {state, verdict ("pass" | "fail" | "incon" | "error", or None for a skipped cell; the
                Summary draws only this), reason (the failure category code, None for blocked/undelivered/pass),
                detail (the wallet's own error text), reached (the flow stage key it got as far
                as), steps (n recorded), flaky, attempts, earlier_attempts, change,
                previous_reason (category code, change "reason" only), blocked_type ({key,
                typed, name, format}: the missing credential's type name and format family when
                typed, else key = the row's collection; blocked only)}
  key       {show_blocked, show_not_counted, show_none, change_since (compared run ts or None),
             reasons: [{key, count}] in display order, "blocked" after "nothing_to_present"}
  fit       {desktop, mobile}

devices   None, or {groups: [{device, wallets: [names]}] (largest group first),
                    compared: None or {ts, changed, of, where (a device, or None for "a different
                    device")}}; "compared" only with one group

flow      None (nothing to draw), or
            {issuance: {steps: [{key, stopped, reasons: [{key, count}]}], done},
             verification: {...}, off_line: None or {count, unrecorded}}

changes   None (no compared run), or
            {since, was_outage, both: None or {n, passed_now, pct_now, passed_then, pct_then},
             left_out_then, new: None or {n, passed, pct}, stopped_then,
             started: [{collection, row, flow, column}], stopped: [...], grouped}
"""

# ---------------------------------------------------------------------------
# Views: overview, matrix, devices, flow, changes
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# overview
# ---------------------------------------------------------------------------


# What the overall figures count (user rules 2026-12-17, four verdicts; supersedes the iter-5
# follow-up rule). Every test case of the shown wallets counts, Errors included: issuer and verifier
# rows the matrix hides for passing nothing, Blocked and Not delivered cells and test cases stopped
# by the test setup. Each counted cell has one verdict (verdict()): pass, fail, incon or error, and
# total = the sum of the four. Still left out: wallets that passed nothing (their columns).
# old.BLOCKED_COUNTS no longer applies here: a Blocked cell is Inconclusive and always counts. The cell
# states, the reason key and the flow line keep the finer states.

VERDICTS = ("pass", "fail", "incon", "error")
# The finer state under each verdict, as the Detailed overview names them.
BREAKDOWN = {"fail": ("failed", "time_limit", "undelivered"),
             "incon": ("blocked",),
             "error": ("setup", "unclassified")}


def verdict(outcome: Optional[str], reason: Optional[str],
            kind: Optional[str] = None) -> Optional[str]:
    """The Summary's verdict of one test case: "pass", "fail", "incon", "error", or None for a
    cell that holds no result (skipped or not tested). User rules 2026-12-17:

      pass   the test case completed successfully (Passed)
      fail   it failed at some point in the tested systems: every Failed category, a time-limit
             inconclusive (reason "processing": no success or error before the time limit, as
             Failed or Error) and Not delivered (kind "undelivered": Android routed the link to
             no wallet)
      incon  inconclusive, no credential to present: Blocked (kind "blocked": the wallet held
             no credential, because its issuance failed in this run). Not the testing system's
             fault, so not an error, and no verdict on the verifier either
      error  an error outside the tested systems: a setup stop (reason in OFF_FLOW_REASONS:
             missing configuration, a PIN prompt, a lost device session) and an unclassified
             error (outcome Error with any other reason, or none: the test raised outside the
             wallet flow's checks)

    `kind` is ReportRun.kind for the cell ("blocked" / "undelivered" / None)."""
    if outcome == "Passed":
        return "pass"
    if outcome not in old.COUNTED_OUTCOMES:
        return None
    if reason in OFF_FLOW_REASONS:
        return "error"
    if kind == "blocked":
        return "incon"
    if kind == "undelivered" or reason == "processing" or outcome == "Failed":
        return "fail"
    return "error"


def detail_of(outcome: Optional[str], reason: Optional[str],
              kind: Optional[str] = None) -> Optional[str]:
    """The finer state under the verdict (a BREAKDOWN entry), "passed" for a pass, None for no
    result."""
    v = verdict(outcome, reason, kind)
    if v is None:
        return None
    if v == "pass":
        return "passed"
    if v == "fail":
        return ("undelivered" if kind == "undelivered" else
                "time_limit" if reason == "processing" else "failed")
    if v == "incon":
        return "blocked"
    return "setup" if reason in OFF_FLOW_REASONS else "unclassified"


def run_verdict(run: ReportRun, flow: str, col: str, agent: str) -> Optional[str]:
    outcome, reason = run.cells.get((flow, col, agent), (None, None))
    return verdict(outcome, reason, run.kind.get((flow, col, agent)))


def in_total(run: ReportRun, flow: str, agent: str, column: str) -> bool:
    """Whether the cell counts in the overall figures (overview, collection and purpose figures,
    history bars and run table): its wallet column is shown, and it has a verdict. Unlike
    in_report() its row need not be shown."""
    return column in run.columns and run_verdict(run, flow, column, agent) is not None


def total_counts(run: ReportRun, agents: Optional[set] = None) -> dict:
    """Over the cells in_total() counts (only the given agents' when `agents` is set):
    "pass", "fail", "incon", "error" (by verdict), "total" (their sum), "blocked",
    "undelivered", "setup",
    and "breakdown" {"fail": {finer state: n}, "error": {...}} (BREAKDOWN)."""
    out = dict.fromkeys(VERDICTS + ("blocked", "undelivered", "setup", "total"), 0)
    breakdown = {v: dict.fromkeys(keys, 0) for v, keys in BREAKDOWN.items()}
    for (flow, col, agent), (outcome, reason) in run.cells.items():
        if agents is not None and agent not in agents:
            continue
        if not in_total(run, flow, agent, col):
            continue
        kind = run.kind.get((flow, col, agent))
        v = verdict(outcome, reason, kind)
        out["total"] += 1
        out[v] += 1
        detail = detail_of(outcome, reason, kind)
        if v in breakdown:
            breakdown[v][detail] += 1
        if detail in ("blocked", "undelivered", "setup"):
            out[detail] += 1
    out["breakdown"] = breakdown
    return out


def overview_purposes(matrix: dict, run) -> list:
    """The overview band's per-purpose figures: every row the run tested, hidden ones included,
    counted as the overall figure is (in_total). Unlike the matrix's purpose bands, a purpose
    whose rows are all hidden still appears, so the figures add up to the overall total."""
    registry = matrix.get("agent_registry") or {}
    figures = {}
    for flow in ("issuance", "verification"):
        for agent in matrix.get(f"{flow}_agents") or []:
            entry = registry.get(agent) or {}
            purpose = entry["purpose"] if entry.get("name") else OTHER_PURPOSE
            for col in _row_cells(matrix, flow, agent):
                if in_total(run, flow, agent, col):
                    f = figures.setdefault(purpose, dict.fromkeys(VERDICTS, 0))
                    f[run_verdict(run, flow, col, agent)] += 1
    out = []
    for key, f in sorted(figures.items(), key=lambda kv: purpose_order(kv[0])):
        total = sum(f.values())
        out.append({"key": key, "passed": f["pass"], "failed": f["fail"],
                    "inconclusive": f["incon"], "errors": f["error"],
                    "total": total, "pct": _pct(f["pass"], total) if total else None})
    return out


def status_view(matrix: dict, layout: list) -> dict:
    """The overview band's figures (render_status), without the dropped-out line. Counted by
    in_total(): total = passed + failed + inconclusive + errors. "not_counted" stays the drawn cells the
    testing side stopped (all of them are among the errors now)."""
    run = ReportRun.of_matrix(matrix)
    counts = total_counts(run)
    total = counts["total"]
    # Only drawn cells: a testing-side stop in a left-out row or column is mentioned nowhere.
    uncounted = sum(_uncounted(cell) for flow, col, agent, cell in _all_cells(matrix)
                    if drawn(run, flow, agent, col))
    groups = matrix.get("agent_groups") or {}
    agents_of = {}
    for (_, _, agent) in run.cells:
        agents_of.setdefault(groups.get(agent, OTHER), set()).add(agent)
    colls = []
    for coll in layout:
        c = total_counts(run, agents_of.get(coll["name"], set()))
        colls.append({
            "key": coll["slug"],
            "name": coll["name"],
            "anchor": f'c-{coll["slug"]}' if coll["blocks"] else None,
            "has_rows": bool(coll["blocks"]),
            "passed": c["pass"],
            "failed": c["fail"],
            "inconclusive": c["incon"],
            "errors": c["error"],
            "total": c["total"],
            "pct": _pct(c["pass"], c["total"]) if c["total"] else None,
            "not_counted": coll["uncounted"],
        })
    errors, ran = run_error_share(run)
    return {
        "purposes": overview_purposes(matrix, run),
        "passed": counts["pass"],
        "total": total,
        "pct": _pct(counts["pass"], total) if total else None,
        "failed": counts["fail"],
        "inconclusive": counts["incon"],
        "errors": counts["error"],
        "breakdown": counts["breakdown"],
        "blocked": counts["blocked"],
        "undelivered": counts["undelivered"],
        "setup": counts["setup"],
        "not_counted": uncounted,
        "outage": {"errors": errors, "ran": ran} if is_outage(errors, ran) else None,
        "collections": colls,
        "version_support": None,
    }


# ---------------------------------------------------------------------------
# matrix
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# The registry: row names, purposes and credential types (config/providers.json)
# ---------------------------------------------------------------------------
# The matrix groups rows by credential purpose -> credential type -> issuer / verifier. All three
# come from the registry entry's `credential_type` ({name, purpose, format, vct|doctype}); the
# row's name from its entry-level `name`. Nothing is mapped in code: an entry without a type sits
# under the purpose "other", untyped.

REGISTRY = REPO_ROOT / "config" / "providers.json"
FORMAT_FAMILY = {"dc+sd-jwt": "sd-jwt", "vc+sd-jwt": "sd-jwt", "mso_mdoc": "mdoc"}
PURPOSE_ORDER = ("identity", "age", "driving", "education", "pension", "health", "membership")
OTHER_PURPOSE = "other"
ROLE_OF = {"issuance": "issuer", "verification": "verifier"}


def format_family(fmt: Optional[str]) -> Optional[str]:
    """"dc+sd-jwt" and "vc+sd-jwt" -> "sd-jwt", "mso_mdoc" -> "mdoc", anything else as it is."""
    return FORMAT_FAMILY.get(fmt, fmt) if fmt else None


def load_registry(registry: Path = REGISTRY) -> dict:
    """{row: {"label", "offer_delivery", "purpose", "name", "format", "family", "id"}} for every registry entry.
    label is the entry's `name` (None without one); purpose, name, format, family and id (the vct
    or doctype) are None for an entry without a credential type. A missing registry gives {}."""
    try:
        data = json.loads(Path(registry).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for section, suffix in (("issuers", "issuer"), ("verifiers", "verifier")):
        for name, entry in (data.get(section) or {}).items():
            if not isinstance(entry, dict):
                continue
            ctype = entry.get("credential_type")
            typed = isinstance(ctype, dict) and bool(ctype.get("name"))
            ctype = ctype if typed else {}
            out[f"{name}_{suffix}"] = {
                "label": entry.get("name") or None,
                "offer_delivery": entry.get("offer_delivery") or None,
                "purpose": (ctype.get("purpose") or OTHER_PURPOSE) if typed else None,
                "name": ctype.get("name") if typed else None,
                "format": ctype.get("format") if typed else None,
                "family": format_family(ctype.get("format")) if typed else None,
                "id": (ctype.get("vct") or ctype.get("doctype")) if typed else None,
            }
    return out


def counting_types(registry: dict) -> dict:
    """matrix["agent_types"] for the counting code in generate_report.py, which keys Blocked on
    the type's `name`: here the exact credential, "<format family> <vct|doctype>". A verifier's
    "no match" is Blocked only when no issuance of that exact credential passed in the wallet's
    column, so PID as SD-JWT and PID as mDoc no longer share a key. Untyped rows keep their
    collection as the key (generate_report.type_keys)."""
    out = {}
    for row, entry in registry.items():
        if entry["name"]:
            ctype = {"name": f'{entry["family"]} {entry["id"] or entry["name"]}',
                     "format": entry["format"]}
            ctype["doctype" if entry["family"] == "mdoc" else "vct"] = entry["id"]
            out[row] = ctype
    return out


def attach_registry(matrix: dict, registry: Optional[dict] = None) -> dict:
    """The matrix with the registry's row names and types (matrix["agent_registry"]) and the
    exact Blocked key (matrix["agent_types"], counting_types). collect() reads the types without
    purpose and with the format in the name; every report goes through this first."""
    registry = load_registry() if registry is None else registry
    return {**matrix, "agent_registry": registry, "agent_types": counting_types(registry)}


def purpose_order(key: str) -> tuple:
    if key in PURPOSE_ORDER:
        return (0, PURPOSE_ORDER.index(key), "")
    return (2, 0, "") if key == OTHER_PURPOSE else (1, 0, key)


def _icon(name: str, role: str) -> dict:
    """The candidate icon files (renderer picks the first that exists), initials and hue."""
    candidates = [f"{role}/{name}.png"]
    stripped = re.sub(r"_(pension|verifier|issuer)$", "", name)
    if stripped != name:
        candidates.append(f"{role}/{stripped}.png")
    return {"candidates": candidates, "initials": old.initials(name),
            "hue": int(hashlib.md5(name.encode()).hexdigest(), 16) % 360}


def _build(info: dict) -> Optional[dict]:
    version = version_label(info)
    if not version:
        return None
    name = str(info.get("version_name") or "").strip()
    code = str(info.get("version_code") or "").strip()
    return {"main": name or None, "code": code or None}


def device_view(info: dict) -> dict:
    """A device as codes (device_phrase without the wording): kind "emulator" | "phone" | None
    (no device name recorded), the phone's model, the platform and its version."""
    name = str(info.get("device_name") or "").strip()
    kind = None
    if name:
        kind = "emulator" if name.startswith("sdk_gphone") else "phone"
    return {"kind": kind, "model": name if kind == "phone" else None,
            "platform": str(info.get("platform") or "Android").strip() or None,
            "version": str(info.get("platform_version") or "").strip() or None}


def column_view(col: dict, info: dict) -> dict:
    """One matrix column header (_wallet_th + wallet_tip as data)."""
    updated = None
    if info.get("updated"):
        updated = {"from": str(info.get("version_before")), "to": str(info.get("version_after"))}
    return {
        "key": col["key"],
        "wallet": col["wallet"],
        "label": col["label"],
        "name": display_name(col["wallet"]),
        "variant": col.get("variant") or None,
        "icon": _icon(col["wallet"], "wallets"),
        "build": _build(info),
        "support": version_support(col["wallet"], str(info.get("version_name") or "") or None),
        "tip": {
            "label": col["label"],
            "no_report": bool(col.get("no_report")),
            "build": _build(info),
            "package": info.get("package") or None,
            "device": device_view(info) if info else None,
            "updated": updated,
            "update_available": bool(not info.get("updated") and info.get("update_available")),
        },
    }


def cell_view(cell: Optional[dict], run: ReportRun, flow: str, col: str, agent: str,
              registry: Optional[dict] = None) -> dict:
    """One matrix cell: its display state and every field its tooltip and caption are built
    from (_outcome_td as data)."""
    blocked = run.blocked.get((flow, col, agent))
    kind = run.kind.get((flow, col, agent), "blocked")
    state = old.display_state(cell, kind if blocked is not None else False)
    if state == "none":
        return {"state": "none"}
    if _uncounted(cell):
        state = "uncounted"
    out = {"state": state,
           "verdict": verdict(cell.get("outcome"), cell.get("reason"),
                              run.kind.get((flow, col, agent))),
           "reason": None, "blocked_type": None}
    reason = cell.get("reason")
    if state == "blocked":
        entry = (registry or {}).get(agent) or {}
        typed = bool(blocked[1]) and bool(entry.get("name"))
        # typed: the credential the wallet lacked, as name + format family; untyped: the
        # collection the row belongs to, as the key.
        out["blocked_type"] = {"key": blocked[0], "typed": typed,
                               "name": entry.get("name") if typed else None,
                               "format": entry.get("family") if typed else None}
    elif state == "undelivered":
        pass
    elif reason:
        out["reason"] = reason
    out["detail"] = cell.get("detail") or None
    out["reached"] = cell.get("stage") or None
    out["steps"] = len(cell.get("steps") or []) if out["reached"] else None
    out["flaky"] = bool(cell.get("flaky"))
    out["attempts"] = out["earlier_attempts"] = None
    if out["flaky"]:
        out["attempts"] = cell["attempts"]
        out["earlier_attempts"] = cell["attempts"] - 1
    change = cell.get("change")
    out["change"] = change if change in CHANGES else None
    out["previous_reason"] = None
    if out["change"] == "reason" and cell.get("previous_reason"):
        out["previous_reason"] = cell["previous_reason"]
    return out


def _type_rank(rows: list, registry: dict) -> dict:
    """{(purpose, name, family): side}: 0 with both an issuer and a verifier in the run, 1
    issuer-only, 2 verifier-only. Taken over every row of the run, before hiding, so a type does
    not move when one of its rows is hidden."""
    flows = {}
    for flow, agent in rows:
        entry = registry.get(agent) or {}
        if entry.get("name"):
            flows.setdefault((entry["purpose"], entry["name"], entry["family"]), set()).add(flow)
    return {key: 0 if len(f) == 2 else (1 if "issuance" in f else 2) for key, f in flows.items()}


def purposes_view(matrix: dict, layout: list, keys: list, run: ReportRun) -> list:
    """The matrix bodies: purpose -> credential type -> role -> rows (spec iter-5 §4.1, §5).
    Shown rows only; a level left empty by hiding is absent. A purpose's passed / total count
    every row of it (in_total), hidden ones included. Order: purposes by PURPOSE_ORDER,
    unknown keys alphabetically, "other" last; types with both roles first, then issuer-only, then
    verifier-only, alphabetical by name and format; the untyped block after the typed ones;
    issuers before verifiers; rows alphabetical by label."""
    registry = matrix.get("agent_registry") or {}
    all_rows = [(flow, agent) for flow in ("issuance", "verification")
                for agent in matrix.get(f"{flow}_agents") or []]
    rank = _type_rank(all_rows, registry)
    shown_rows = [row for coll in layout for block in coll["blocks"] for row in block["rows"]]
    tree = {}

    def row_purpose(agent):
        entry = registry.get(agent) or {}
        return entry["purpose"] if entry.get("name") else OTHER_PURPOSE

    for flow, agent in shown_rows:
        entry = registry.get(agent) or {}
        if entry.get("name"):
            purpose, tkey = entry["purpose"], (entry["purpose"], entry["name"], entry["family"])
        else:
            purpose, tkey = OTHER_PURPOSE, None
        tree.setdefault(purpose, {}).setdefault(tkey, []).append((flow, agent))

    def row_view(flow, agent):
        data = matrix.get(flow) or {}
        entry = registry.get(agent) or {}
        return {
            "flow": flow,
            "agent": agent,
            "label": entry.get("label") or row_label(agent),
            "full_label": display_name(agent),
            "offer_delivery": entry.get("offer_delivery"),
            "icon": _icon(agent, "agents"),
            "cells": [cell_view((data.get(k) or {}).get(agent), run, flow, k, agent, registry)
                      for k in keys],
        }

    purposes = []
    for purpose in sorted(tree, key=purpose_order):
        types = tree[purpose]
        typed = sorted((t for t in types if t), key=lambda t: (rank.get(t, 2), t[1].lower(),
                                                                t[2] or ""))
        out_types, p_passed, p_total, p_uncounted = [], 0, 0, 0
        for tkey in typed + ([None] if None in types else []):
            rows = types[tkey]
            roles = []
            for flow in ("issuance", "verification"):
                members = [row_view(f, a) for f, a in rows if f == flow]
                if not members:
                    continue
                # Two rows of one role with the same name (authbound_issuer and the issuance test
                # of authbound_verifier) are told apart by their full names.
                labels = [r["label"] for r in members]
                for r in members:
                    if labels.count(r["label"]) > 1:
                        r["label"] = r["full_label"]
                members.sort(key=lambda r: (r["label"].lower(), r["agent"]))
                roles.append({"role": ROLE_OF[flow], "rows": members})
            for flow, agent in rows:
                cells = _row_cells(matrix, flow, agent)
                p_uncounted += sum(_uncounted(cells.get(k)) for k in keys)
            ids = []
            for _, agent in rows:
                entry = registry.get(agent) or {}
                pair = [p for p in (entry.get("format"), entry.get("id")) if p]
                if tkey and pair and pair not in ids:
                    ids.append(pair)
            out_types.append({
                "key": f"{tkey[1]}/{tkey[2]}" if tkey else "untyped",
                "name": tkey[1] if tkey else None,
                "format": tkey[2] if tkey else None,
                "ids": ids,
                "roles": roles,
            })
        # The purpose figure counts as the overview does (in_total): its hidden rows too.
        p_errors = p_incon = 0
        for flow, agent in all_rows:
            if row_purpose(agent) != purpose:
                continue
            for col in _row_cells(matrix, flow, agent):
                if in_total(run, flow, agent, col):
                    p_total += 1
                    v = run_verdict(run, flow, col, agent)
                    p_passed += v == "pass"
                    p_errors += v == "error"
                    p_incon += v == "incon"
        purposes.append({
            "key": purpose,
            "anchor": f"p-{slugify(purpose)}",
            "passed": p_passed,
            "total": p_total,
            "pct": _pct(p_passed, p_total) if p_total else None,
            "inconclusive": p_incon,
            "errors": p_errors,
            "not_counted": p_uncounted,
            "types": out_types,
        })
    return purposes


def matrix_view(matrix: dict, layout: list, shown: set) -> dict:
    run = ReportRun.of_matrix(matrix)
    empty = {"empty": None, "columns": [], "purposes": [],
             "key": {"show_blocked": False, "show_not_counted": False, "show_none": False,
                     "change_since": None, "reasons": []},
             "fit": {"desktop": False, "mobile": False}}
    if not matrix.get("issuance_agents") and not matrix.get("verification_agents"):
        return {**empty, "empty": "no_tests"}
    keys = union_columns(matrix, layout)
    colls = [coll for coll in layout if coll["blocks"]]
    if not colls or not keys:
        return {**empty, "empty": "no_pass"}
    columns = {c["key"]: c for c in matrix.get("columns") or []}
    info = matrix.get("wallet_info") or {}
    purposes = purposes_view(matrix, layout, keys, run)
    counts = shown_reason_counts(matrix, shown)
    reasons = []
    for key in FAILURE_CATEGORIES:
        if counts.get(key):
            reasons.append({"key": key, "count": counts[key]})
        if key == "nothing_to_present" and counts.get("blocked"):
            reasons.append({"key": "blocked", "count": counts["blocked"]})
    return {
        "empty": None,
        "columns": [column_view(columns[k], info.get(columns[k]["wallet"]) or {}) for k in keys],
        "purposes": purposes,
        "key": {
            "show_blocked": any(key in shown for key in run.blocked),
            "show_none": any(cell["state"] == "none" for p in purposes for t in p["types"]
                             for r in t["roles"] for row in r["rows"] for cell in row["cells"]),
            "show_not_counted": any(_uncounted(cell) for flow, col, agent, cell
                                    in _all_cells(matrix) if (flow, col, agent) in shown),
            "change_since": matrix.get("compared_to"),
            "reasons": reasons,
        },
        "fit": {"desktop": len(keys) <= old.FIT_DESKTOP_COLUMNS,
                "mobile": len(keys) <= old.FIT_MOBILE_COLUMNS},
    }


# ---------------------------------------------------------------------------
# devices
# ---------------------------------------------------------------------------


def devices_view(matrix: dict, wallets: list, earlier: Optional[dict]) -> Optional[dict]:
    """devices_note as data: wallets grouped by device phrase, and the compared-run clause."""
    info = matrix.get("wallet_info") or {}
    keys = sorted({w for w in wallets if info.get(w)},
                  key=lambda w: (display_name(w).lower(), w))
    groups: dict = {}
    for w in keys:
        groups.setdefault(old.device_phrase(info[w]), []).append(display_name(w))
    device_of = {old.device_phrase(info[w]): device_view(info[w]) for w in keys}
    for names in groups.values():
        names[:] = sorted(dict.fromkeys(names), key=str.lower)
    if not groups:
        return None
    ordered = [{"device": device_of[phrase], "wallets": names}
               for phrase, names in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    compared = None
    if len(groups) == 1:
        changed = [p for p in (old._device_was(w, info[w], earlier) for w in keys) if p]
        if changed:
            was = {old.device_phrase(w): device_view(w)
                   for w in (((earlier or {}).get("wallets") or {}).get(k) for k in keys) if w}
            compared = {"ts": str(earlier.get("run_ts")), "changed": len(changed),
                        "of": len(keys),
                        "where": was[changed[0]] if len(set(changed)) == 1 else None}
    return {"groups": ordered, "compared": compared}


# ---------------------------------------------------------------------------
# flow
# ---------------------------------------------------------------------------


def flow_view(matrix: dict, shown: set) -> Optional[dict]:
    """render_flow_line as data; None when the section would not be drawn."""
    data = old.stage_breakdown(matrix, shown)
    active = sum(d["done"] + d["off_flow"] + sum(v["n"] for v in d["stages"].values())
                 for d in data.values())
    if not active:
        return None
    out = {}
    off = {}
    for suite, _ in SUITES:
        d = data[suite]
        steps = []
        for key, meta in FLOW_STAGES:
            if not stage_applies(meta, suite):
                continue
            reasons = sorted(d["stages"][key]["reasons"].items(), key=lambda kv: (-kv[1], kv[0]))
            steps.append({"key": key, "stopped": d["stages"][key]["n"],
                          "reasons": [{"key": r, "count": n} for r, n in reasons]})
        out[suite] = {"steps": steps, "done": d["done"]}
        for reason, n in d["off_reasons"].items():
            off[reason] = off.get(reason, 0) + n
    total = sum(off.values())
    out["off_line"] = ({"count": total, "unrecorded": not set(off) <= set(OFF_FLOW_REASONS)}
                       if total else None)
    return out


# ---------------------------------------------------------------------------
# "Since the run of ..."
# ---------------------------------------------------------------------------


def changes_view(matrix: dict, layout: list, earlier: Optional[dict]) -> Optional[dict]:
    """_change_sentences and _moves as data; None without a compared run."""
    compared = matrix.get("compared_to")
    if not compared:
        return None
    both = both_pass = new = new_pass = fixed = broke = stopped_then = left_then = 0
    run = ReportRun.of_matrix(matrix)
    was = ReportRun.of_entry(earlier, matrix_type_keys(matrix)) if earlier else None
    for flow, col, agent, cell in _all_cells(matrix):
        if not in_report(run, flow, agent, col):
            continue
        change = cell.get("change")
        if change == "new":
            new += 1
            new_pass += _passed(cell)
            continue
        if cell.get("previous_uncounted"):
            stopped_then += 1
            continue
        both += 1
        both_pass += _passed(cell)
        fixed += change == "fixed"
        broke += change == "broke"
        left_then += bool(was) and not drawn(was, flow, agent, col)
    then = both_pass - fixed + broke
    was_outage = False
    if earlier:
        errors, ran = run_error_share(ReportRun.of_entry(earlier))
        was_outage = is_outage(errors, ran)

    labels = {c["key"]: c["label"] for c in matrix.get("columns") or []}
    started, stopped = [], []
    for coll in layout:
        for block in coll["blocks"]:
            for flow, agent in block["rows"]:
                for col in coll["columns"]:
                    cell = ((matrix.get(flow) or {}).get(col) or {}).get(agent)
                    change = (cell or {}).get("change")
                    if change not in ("fixed", "broke"):
                        continue
                    item = {"collection": coll["name"], "row": row_label(agent),
                            "flow": flow, "column": labels.get(col, col)}
                    (started if change == "fixed" else stopped).append(item)
    return {
        "since": compared,
        "was_outage": was_outage,
        "both": ({"n": both, "passed_now": both_pass, "pct_now": _pct(both_pass, both),
                  "passed_then": then, "pct_then": _pct(then, both)} if both else None),
        "left_out_then": left_then,
        "new": ({"n": new, "passed": new_pass, "pct": _pct(new_pass, new)} if new else None),
        "stopped_then": stopped_then,
        "started": started,
        "stopped": stopped,
        "grouped": len({m["collection"] for m in started + stopped}) > 1,
    }


# ---------------------------------------------------------------------------
# the parts the orchestrator merges into report.json
# ---------------------------------------------------------------------------


def matrix_parts(matrix: dict, layout: list, shown: set, earlier: Optional[dict],
                 history: list) -> dict:
    view = matrix_view(matrix, layout, shown)
    wallets = list(dict.fromkeys(c["wallet"] for c in view["columns"]))
    return {
        "overview": status_view(matrix, layout),
        "matrix": view,
        "devices": devices_view(matrix, wallets, earlier) if view["columns"] else None,
        "flow": flow_view(matrix, shown),
        "changes": changes_view(matrix, layout, earlier),
    }


HISTORY_SHAPE = """The history views of report.json: count bars, run table, testing-tool changelog, dropped out.

`history_parts(matrix, layout, shown, history, tool_changes, run_table_limit)` returns
{"history": {...}, "changelog": {...}, "dropped": {...} or None}. Everything here is a pure
function over the old counting code (generate_report.py), which stays the one place for the rules
(chart_runs, chart_selection, major_change, run_figures, dropouts, prepare_tool_changes ...),
except that run_figures / chart_runs are wrapped here to count by in_total().
The renderer only formats and does geometry; it decides nothing.

Shape (dates as run_ts or ISO "YYYY-MM-DD"; every percentage an integer, rounded half-up):

history.summary / history.detailed   (null: no chart, nothing to say)
  note        null, or "no_other_run" (summary only: fewer than two runs in the last 7 days; then
              there are no slots/panels, the page shows the fixed one-line note)
  scale       {"step": axis step, "nice_all": the All panel's axis top}   (one scale per view)
  slots       left to right. Run: {"kind": "run", "ts", "current", "in_week", "why": [codes
              that put it in the chart (or, in the week, the triggers it fired): see why_view],
              "outage": null |
              {"errors", "ran"}, "gap": null | {"kind": "no_result"|"nothing_passed", "n"},
              "drop": {"out": [...], "back": [...], "joined": [...]}}
              Break: {"kind": "break", "runs": n skipped, "first": ts, "last": ts, "no_result",
              "nothing_passed", "outages"} (counts of the skipped runs by kind)
  counts      {"runs": run slots, "week": of them in the last 7 days, "earlier": the rest}
  week        detailed only: [first slot index, last slot index] of the week's runs, or null
  years       detailed only: the years of the shown runs, ascending
  glyphs      the baseline glyphs drawn, in sentence order: "no_result", "nothing_passed", "outage"
  panels      summary: the All panel only; detailed: All, then one per collection with a bar.
              {"key", "name" (None for the All panel), "other": the Other collection, "nice": axis top, "cells": one per
              slot: null (nothing: a break, or no bar and no glyph) | {"passed", "failed",
              "no_verdict" (inconclusive + errors), "total", "pct",
              "not_counted" (0 since 2026-12-17)} (a bar) | {"glyph": "outage"|
              "nothing_passed"|"no_result"} (a mark on the baseline, the slot says why),
              "now": this run's split (+ "total", "not_counted") or null, "absent": null |
              {"last": ts, "passed", "failed", "no_verdict"} (not in this run; its
              last bar),
              "gap": null | {"kind", "n"} (the current run has no figure at all)}
  Exactly one of now / absent / gap is non-null in the heading, or none.

history.run_table   null with fewer than two runs, else
  {"collections": [names, registry order, Other last], "of": runs recorded, "listed": rows,
   "rows": newest first: {"ts", "current", "all": null | figures, "collections": {name: figures
   or null}, "outage": null | {"errors", "ran"}, "gap": null | {"kind", "n"} (no figure),
   "chart": {"in_week", "why": [codes, as in slots]}, "builds": [{"wallet", "version", "code": null | the build
   number shown in brackets}], "tool_updates": [{"n": entry number or null, "wallet", "version"}],
   "drop": {"out", "back", "joined"}}}   figures = {"passed", "failed", "no_verdict",
  "total", "pct", "not_counted"}

changelog   {"strip_drawn": the strip under the All panel has marks, "entries": [...]} newest first,
            wallet and tool-wide entries mixed by date: {"n": number or null (tool-wide), "tag",
            "date", "note" (the tag's text, as written), "wallet": null | {"name", "version"}, "affected": null | {"from",
            "given": the tag named the date}, "strip": null (not drawn) | {"lane", "from", "to"}
            (percent of the plot width)}.

dropped     {"since": ts of the comparison run, "names": [...]} or null.
"""

# ---------------------------------------------------------------------------
# Views: history, changelog, dropped out
# ---------------------------------------------------------------------------

GAP_KINDS = {"no result": "no_result", "nothing passed": "nothing_passed"}


# ---------------------------------------------------------------------------
# small pieces
# ---------------------------------------------------------------------------

def _gap(gap) -> Optional[dict]:
    return {"kind": GAP_KINDS[gap[0]], "n": gap[1]} if gap else None


def _outage(run: dict) -> Optional[dict]:
    return ({"errors": run["figs"]["errors"], "ran": run["figs"]["ran"]}
            if run["outage"] else None)


def _drop(run: dict) -> dict:
    drop = run["drop"]
    return {"out": list(drop["out"]), "back": list(drop["back"]),
            "joined": list(drop.get("joined") or [])}


def why_view(run: dict) -> list:
    """generate_report.major_change as codes: why `run` is a major change against its comparison
    run (run["ref"]), in the same order. Each item is {"kind": ..., ...}:
      colls_joined / colls_left   {"names": [collections]}
      total / passed              {"from": n, "to": n}
      out / back / joined         {"names": [wallets]} (wallets that dropped out, returned, joined)
    Empty when the run has no comparison run or is not a major change."""
    before = run.get("ref")
    if not before:
        return []
    why = []
    if run["figs"]["colls"] and before["figs"]["colls"]:
        now, was = set(run["figs"]["colls"]), set(before["figs"]["colls"])
        for names, kind in ((now - was, "colls_joined"), (was - now, "colls_left")):
            if names:
                ordered = [n for n in list(run["figs"]["colls"]) + list(before["figs"]["colls"])
                           if n in names]
                why.append({"kind": kind, "names": list(dict.fromkeys(ordered))})
    if _moved(run["total"], before["total"]):
        why.append({"kind": "total", "from": before["total"], "to": run["total"]})
    if _moved(run["all"][0], before["all"][0], MAJOR_PASSES):
        why.append({"kind": "passed", "from": before["all"][0], "to": run["all"][0]})
    drop = run.get("drop") or {}
    for kind, key in (("out", "out_wallets"), ("back", "back_wallets"),
                      ("joined", "joined_wallets")):
        if drop.get(key):
            why.append({"kind": kind, "names": list(drop[key])})
    return why


def run_figures(entry: dict, groups: dict, type_of=None) -> dict:
    """generate_report.run_figures' dict under in_total() and the verdicts: "all" and "colls" are
    (passed, failed, inconclusive + errors) over every cell of the run's shown wallets, hidden issuer and
    verifier rows and setup stops included, so "uncounted" is 0. A record with no cells keeps
    its stored totals (Passed, Failed, Error)."""
    figs = old.run_figures(entry, groups, type_of)
    if not entry.get("cells"):
        return figs
    run = ReportRun.of_entry(entry, type_of)
    allc, colls = [0, 0, 0], {}
    for flow, col, agent in run.cells:
        if not in_total(run, flow, agent, col):
            continue
        i = {"pass": 0, "fail": 1}.get(run_verdict(run, flow, col, agent), 2)
        allc[i] += 1
        colls.setdefault(groups.get(agent, OTHER), [0, 0, 0])[i] += 1
    order = list(dict.fromkeys(groups.values())) + [OTHER]
    return {**figs, "all": tuple(allc), "uncounted": 0, "uncounted_colls": {},
            "colls": {g: tuple(colls[g]) for g in order if g in colls}}


def chart_runs(history: list, current_ts: str, groups: dict, type_of=None) -> list:
    """generate_report.chart_runs, each run counted by run_figures() above. Whether a run has a
    bar does not change: a run with a shown wallet has a pass, so a total under either rule."""
    runs = old.chart_runs(history, current_ts, groups, type_of)
    for run in runs:
        figs = run_figures(run["entry"], groups, type_of)
        run.update({"figs": figs, "all": figs["all"], "total": sum(figs["all"])})
    return runs


def _figures(val: tuple, not_counted: int) -> dict:
    total = sum(val)
    # "no_verdict": inconclusive and errors together since 2026-12-17.
    return {"passed": val[0], "failed": val[1], "no_verdict": val[2],
            "total": total, "pct": _pct(val[0], total), "not_counted": not_counted}


def _iso(d) -> Optional[str]:
    return d.isoformat() if d else None


# ---------------------------------------------------------------------------
# slots and the testing-tool strip
# ---------------------------------------------------------------------------

def slot_list(sel: dict) -> list:
    """The slots, left to right: [("break", skipped runs) | ("run", run)]."""
    slots = []
    for r in sel["shown"]:
        if r["ts"] in sel["breaks"]:
            slots.append(("break", sel["breaks"][r["ts"]]))
        slots.append(("run", r))
    return slots


def strip_marks(slots: list, entries: list) -> list:
    """Where the testing-tool updates are drawn under the All panel: [(entry, lane, from %, to %)]
    in entry order. The arithmetic of generate_report.notes_strip, as data: one lane per
    overlapping entry, at most NOTE_LANES; an entry that fits in none, or whose date is before the
    first slot, is not drawn."""
    if not slots or not entries:
        return []
    first_day = _slot_days(slots[0])[0]
    ends, marks = [], []
    for e in entries:
        if e["date"] < first_day:
            continue
        pd = tool_pos(slots, e["date"])
        ps = tool_pos(slots, e["start"]) if e["start"] and e["start"] < e["date"] else pd
        if ps >= pd:
            ps = pd
        x0 = ps * NOTE_PX / 100
        x1 = pd * NOTE_PX / 100 + (2 if pd > 90 else 14)
        lane = next((i for i in range(NOTE_LANES)
                     if i >= len(ends) or ends[i] < x0 - 8), None)
        if lane is None:
            continue
        if lane == len(ends):
            ends.append(x1)
        else:
            ends[lane] = x1
        marks.append((e, lane, ps, pd))
    return marks


def slot_view(slot: tuple, current_ts: str, sel: dict) -> dict:
    kind, item = slot
    if kind == "break":
        skipped = item
        return {"kind": "break", "runs": len(skipped), "first": skipped[0]["ts"],
                "last": skipped[-1]["ts"],
                "no_result": sum(1 for r in skipped if r["gap"] and not r["outage"]
                                 and r["gap"][0] == "no result"),
                "nothing_passed": sum(1 for r in skipped if r["gap"] and not r["outage"]
                                      and r["gap"][0] == "nothing passed"),
                "outages": sum(1 for r in skipped if r["outage"])}
    in_week = item["ts"] in sel["week"]
    fired = sel["trig"] if in_week else sel["why"]
    why = why_view(item) if item["ts"] in fired else []
    return {"kind": "run", "ts": item["ts"], "current": item["ts"] == current_ts,
            "in_week": in_week, "why": why, "outage": _outage(item),
            "gap": _gap(item["gap"]), "drop": _drop(item)}


def panel_view(name: str, slots: list, current_ts: str, step: int) -> dict:
    """One series' panel (see the module docstring)."""
    is_all = name == TREND_ALL
    values = []                                # per slot: (passed, failed, errors) or None
    for kind, item in slots:
        if kind == "run":
            values.append(item["all"] if is_all and item["bar"] else
                          (None if is_all else item["figs"]["colls"].get(name)))
        else:
            values.append(None)
    biggest = max((sum(v) for v in values if v), default=0)
    nice = max(step, -(-biggest // step) * step)

    def unc(run):
        return (run["figs"]["uncounted"] if is_all
                else run["figs"]["uncounted_colls"].get(name, 0))

    cells = []
    for (kind, run), val in zip(slots, values):
        if kind == "break":
            cells.append(None)
        elif val is not None:
            cells.append(_figures(val, unc(run)))
        elif (run["gap"] or run["outage"]) and (
                not run["outage"] or is_all or name in run["figs"]["ran_colls"]):
            gk = "outage" if run["outage"] else GAP_KINDS[run["gap"][0]]
            cells.append({"glyph": gk})
        else:
            cells.append(None)

    runs_here = [item for kind, item in slots if kind == "run"]
    current = next((r for r in runs_here if r["ts"] == current_ts), None)
    cur_val = None
    if current:
        cur_val = current["all"] if is_all and current["bar"] else \
            (None if is_all else current["figs"]["colls"].get(name))
    now = absent = gap = None
    if cur_val:
        now = _figures(cur_val, unc(current))
    else:
        prior = [(r, v) for (kind, r), v in zip(slots, values) if kind == "run" and v]
        if prior:
            r, v = prior[-1]
            absent = {"last": r["ts"], "passed": v[0], "failed": v[1], "no_verdict": v[2]}
        elif current and current["gap"]:
            gap = _gap(current["gap"])
    return {"key": "all" if is_all else slugify(name), "name": None if is_all else name,
            "other": name == OTHER,
            "nice": nice, "cells": cells, "now": now, "absent": absent, "gap": gap}


def bars_view(runs: list, current_ts: str, groups: dict, detailed: bool,
              tool: Optional[dict] = None) -> tuple:
    """(view or None, strip marks). Summary: the All panel, the last 7 days only, no breaks, and
    a note when that week holds fewer than two runs. Detailed: All and one panel per collection,
    the week plus the earlier runs that changed a lot, with breaks and the week's bracket."""
    if len(runs) < 2:
        return None, []
    sel = chart_selection(runs, week_only=not detailed)
    shown = sel["shown"]
    if len(shown) < 2 or not any(r["bar"] for r in shown):
        return (None if detailed else {"note": "no_other_run"}), []
    slots = slot_list(sel)
    biggest = max(r["total"] for r in shown)
    step = bar_step(biggest)
    nice_all = -(-biggest // step) * step
    names = [TREND_ALL]
    if detailed:
        order = list(dict.fromkeys(groups.values())) + [OTHER]
        names += [g for g in order if any(r["figs"]["colls"].get(g) for r in shown)]
    marks = strip_marks(slots, (tool or {}).get("wallet") or []) if detailed else []
    week_idx = [i for i, (kind, item) in enumerate(slots)
                if kind == "run" and item["ts"] in sel["week"]]
    n_run = sum(1 for kind, _ in slots if kind == "run")
    glyphs = []
    if any(r["gap"] and r["gap"][0] == "no result" and not r["outage"] for r in shown):
        glyphs.append("no_result")
    if any(r["gap"] and r["gap"][0] == "nothing passed" and not r["outage"] for r in shown):
        glyphs.append("nothing_passed")
    if any(r["outage"] for r in shown):
        glyphs.append("outage")
    view = {"note": None, "scale": {"step": step, "nice_all": nice_all},
            "slots": [slot_view(s, current_ts, sel) for s in slots],
            "counts": {"runs": n_run, "week": len(week_idx), "earlier": n_run - len(week_idx)},
            "glyphs": glyphs,
            "panels": [panel_view(name, slots, current_ts, step) for name in names]}
    if detailed:
        view["week"] = [week_idx[0], week_idx[-1]] if week_idx else None
        view["years"] = sorted({r["dt"].year for r in shown})
    return view, marks


# ---------------------------------------------------------------------------
# run table
# ---------------------------------------------------------------------------

def builds_view(entry: dict, earlier: list, visible: set) -> list:
    """generate_report._builds_changed as data: [{"wallet", "version", "code"}] where the page
    reads "<wallet> <version>" and, when "code" is not null, " (<code>)"."""
    out = []
    for wallet, info in sorted((entry.get("wallets") or {}).items()):
        if wallet not in visible:
            continue
        was = next((r["wallets"][wallet] for r in earlier
                    if (r.get("wallets") or {}).get(wallet)), None)
        if not was:
            continue
        name, code = info.get("version_name"), info.get("version_code")
        if str(was.get("version_code")) == str(code):
            continue
        if name and was.get("version_name") == name:
            out.append({"wallet": display_name(wallet), "version": str(name), "code": str(code)})
        else:
            out.append({"wallet": display_name(wallet), "version": str(name or code),
                        "code": None})
    return out


def tool_updates_view(prep: dict) -> dict:
    """{run ts: [{"n", "wallet", "version"}]}: the testing-tool lines of the Builds cell of the
    first run on or after each entry's date (generate_report.tool_lines as data)."""
    out = {}
    for e in prep["wallet"]:
        if e["ts"]:
            out.setdefault(e["ts"], []).append(
                {"n": e["n"], "wallet": e["wallet"], "version": e["version"]})
    for e in prep["wide"]:
        if e["ts"]:
            out.setdefault(e["ts"], []).append({"n": None, "wallet": None, "version": None})
    return out


def run_table_view(runs: list, current_ts: str, groups: dict, tool: Optional[dict] = None,
                   limit: Optional[int] = None) -> Optional[dict]:
    """"Run history": the recorded runs up to the current one, newest first (the latest `limit`
    of them), with the chart's figures and what put each run in the chart."""
    if len(runs) < 2:
        return None
    sel = chart_selection(runs)
    listed_idx = list(range(len(runs) - 1, -1, -1))
    if limit:
        listed_idx = listed_idx[:limit]
    listed = [runs[i] for i in listed_idx]
    order = list(dict.fromkeys(groups.values())) + [OTHER]
    names = [g for g in order if any(r["figs"]["colls"].get(g) for r in listed)]
    tool_at = tool_updates_view(tool or {"wallet": [], "wide": []})
    cur_run = next((r for r in runs if r["ts"] == current_ts), None)
    visible = ({col.partition("-")[0] for col in ReportRun.of_entry(cur_run["entry"]).columns}
               if cur_run else None)
    rows = []
    for i in listed_idx:
        run = runs[i]
        figs = run["figs"]
        if run["bar"]:
            all_fig = _figures(run["all"], figs["uncounted"])
            colls = {g: (_figures(figs["colls"][g], figs["uncounted_colls"].get(g, 0))
                         if figs["colls"].get(g) else None) for g in names}
        else:
            all_fig, colls = None, {g: None for g in names}
        fired = sel["trig"] if run["ts"] in sel["week"] else sel["why"]
        why = why_view(run) if run["ts"] in fired else []
        own = ReportRun.of_entry(run["entry"]).columns
        builds = builds_view(
            run["entry"], [r["entry"] for r in reversed(runs[:i])],
            {col.partition("-")[0] for col in own} if visible is None else visible)
        rows.append({"ts": run["ts"], "current": run["ts"] == current_ts, "all": all_fig,
                     "collections": colls, "outage": _outage(run),
                     "gap": _gap(run["gap"]) if not run["bar"] else None,
                     "chart": {"in_week": run["ts"] in sel["week"], "why": why},
                     "builds": builds, "tool_updates": tool_at.get(run["ts"], []),
                     "drop": _drop(run)})
    return {"collections": names, "of": len(runs), "listed": len(rows), "rows": rows}


# ---------------------------------------------------------------------------
# changelog and dropped out
# ---------------------------------------------------------------------------

def changelog_view(prep: dict, marks: list) -> dict:
    """The testing-tool changelog rows, newest first, with each wallet entry's strip mark."""
    wallet, wide = prep["wallet"], prep["wide"]
    strip = {e["n"]: (lane, ps, pd) for e, lane, ps, pd in marks}
    rows = sorted([(e["date"], 1, e["n"], e) for e in wallet]
                  + [(e["date"], 0, -i, e) for i, e in enumerate(reversed(wide))],
                  key=lambda t: t[:3], reverse=True)
    entries = []
    for day, is_wallet, _, e in rows:
        if is_wallet:
            mark = strip.get(e["n"])
            entries.append({
                "n": e["n"], "tag": e["tag"], "date": day.isoformat(), "note": e["note"],
                "wallet": {"name": e["wallet"], "version": e["version"]},
                "affected": ({"from": e["start"].isoformat(), "given": bool(e.get("given"))}
                             if e["start"] and e["start"] < day else None),
                "strip": ({"lane": mark[0], "from": mark[1], "to": mark[2]} if mark else None)})
        else:
            entries.append({"n": None, "tag": e["tag"], "date": day.isoformat(),
                            "note": e["note"], "wallet": None, "affected": None, "strip": None})
    return {"strip_drawn": bool(marks), "entries": entries}


def dropped_view(runs: list, current_ts: str) -> Optional[dict]:
    """What the current run dropped out of against its comparison run, or None
    (generate_report.dropped_note as data)."""
    run = next((r for r in runs if r["ts"] == current_ts), None)
    if not run or not run["ref"] or not run["drop"]["out"]:
        return None
    return {"since": run["ref"]["ts"], "names": list(run["drop"]["out"])}


def history_parts(matrix: dict, layout: list, shown: set, history: list,
                  tool_changes: Optional[list], run_table_limit: Optional[int] = None) -> dict:
    current = matrix["run_ts"]
    groups = matrix.get("agent_groups") or {}
    type_of = matrix_type_keys(matrix)
    tool = prepare_tool_changes(tool_changes or [], history, current)
    runs = chart_runs(history, current, groups, type_of)
    summary, _ = bars_view(runs, current, groups, detailed=False)
    detailed, marks = bars_view(runs, current, groups, detailed=True, tool=tool)
    return {
        "history": {"summary": summary, "detailed": detailed,
                    "run_table": run_table_view(runs, current, groups, tool, run_table_limit)},
        "changelog": changelog_view(tool, marks),
        "dropped": dropped_view(runs, current),
    }


def build_report(matrix: dict, history: list, tool_changes: list,
                 generated: Optional[str] = None, tester_commit: Optional[str] = None) -> dict:
    """report.json for the current run (plan 2.2). `history` is every recorded run, the current
    one included, as run records (or old history entries: both read the same).

    The sections come from two functions that each return a dict of top-level keys:
    matrix_parts: overview (without "dropped"), matrix, devices, flow, changes;
    history_parts: history, changelog and the overview's "dropped"."""
    layout = visible_layout(matrix)
    shown = shown_cells(layout)
    earlier = next((r for r in history if r.get("run_ts") == matrix.get("compared_to")), None)
    parts = matrix_parts(matrix, layout, shown, earlier, history) if matrix_parts else {}
    hist = (history_parts(matrix, layout, shown, history, tool_changes, RUN_TABLE_LIMIT)
            if history_parts else {})
    overview = {**parts.get("overview", {}), "dropped": hist.get("dropped")}
    was_outage = False
    if earlier:
        errors, ran = run_error_share(ReportRun.of_entry(earlier))
        was_outage = is_outage(errors, ran)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated": generated or iso_now(),
        "generator": {"file": "generate_report_data.py", "tester_commit": tester_commit},
        "run": {"ts": matrix["run_ts"], "compared_to": matrix.get("compared_to"),
                "compared_was_outage": was_outage, "history_runs": len(history)},
        "overview": overview,
        "matrix": parts.get("matrix", {}),
        "devices": parts.get("devices"),
        "flow": parts.get("flow"),
        "changes": parts.get("changes"),
        "history": hist.get("history", {}),
        "changelog": hist.get("changelog", {"entries": []}),
        "about": {"has_history": len(history) > 1},
    }


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_dir", nargs="?", help="Path to a reports/<timestamp> directory")
    ap.add_argument("--out", default=None, metavar="DIR",
                    help=f"Write DIR/report.json and DIR/runs/<run_ts>.json (default: "
                         f"{DEFAULT_DATA.relative_to(REPO_ROOT)}/, gitignored)")
    ap.add_argument("--site", default=None, metavar="DIR",
                    help="A clone of the Pages repo: write DIR/data/report.json and "
                         "DIR/data/runs/<run_ts>.json, and read the history from there. The "
                         "only way to write into a clone.")
    ap.add_argument("--history-from", default=None, metavar="DIR",
                    help="Read the earlier runs from this runs directory (read-only)")
    ap.add_argument("--no-history", action="store_true",
                    help="Do not read earlier runs: a page for this run alone")
    ap.add_argument("--import-history", default=None, metavar="FILE",
                    help="One-off: split an old .report_history.json into run records "
                         "(needs --site)")
    ap.add_argument("--source", default="nightly", choices=("nightly", "import", "backfill"),
                    help="What to record as this run's source (default nightly)")
    ap.add_argument("--no-tag-fetch", action="store_true",
                    help="Read the testing-tool changelog from the tags already in the "
                         "checkout, without fetching them first")
    ap.add_argument("--tags-repo", default=None, metavar="DIR",
                    help="Repository whose annotated tags give the testing-tool changelog "
                         "(default: this checkout)")
    args = ap.parse_args(argv)

    if args.import_history:
        if not args.site:
            ap.error("--import-history needs --site")
        written = import_history(Path(args.import_history), Path(args.site))
        print(f"wrote {len(written)} run records to {Path(args.site) / 'data' / 'runs'}")
        if not args.run_dir:
            return 0
    if not args.run_dir:
        ap.error("a run directory is required")
    if args.site and args.out:
        ap.error("--site and --out contradict each other")

    run_dir = resolve_run_dir(args.run_dir)
    if args.site:
        data_dir = Path(args.site) / "data"
        history_dir = data_dir / "runs"
    else:
        data_dir = Path(args.out) if args.out else DEFAULT_DATA
        history_dir = Path(args.history_from) if args.history_from else None
    if args.history_from and args.site:
        history_dir = Path(args.history_from)
    if args.no_history:
        history_dir = None
    runs_dir = data_dir / "runs"

    try:
        history = load_runs(history_dir)
    except SchemaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    matrix = attach_registry(collect(run_dir))
    # The page compares against the run that really came before this one.
    annotate_changes(matrix, previous_run(history, matrix["run_ts"]))
    record = run_record(matrix, args.source)
    history = [r for r in history if r.get("run_ts") != record["run_ts"]] + [record]
    history.sort(key=lambda r: str(r["run_ts"]))

    tool_changes = load_tool_changes(args.tags_repo, fetch=not args.no_tag_fetch)
    report = build_report(matrix, history, tool_changes, generated=record["generated"])

    write_json_atomic(runs_dir / f"{record['run_ts']}.json", record)
    write_json_atomic(data_dir / "report.json", report)
    print(f"wrote {runs_dir / (record['run_ts'] + '.json')}")
    print(f"wrote {data_dir / 'report.json'} ({len(history)} run"
          f"{'s' if len(history) != 1 else ''} in the history)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
