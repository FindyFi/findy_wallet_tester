#!/usr/bin/env python3
"""Generate a compact wallet x agent interop matrix from a pytest run.

Reads pytest-html report.html files inside a given run directory and emits
a self-contained, embeddable HTML report (plus a JSON twin) under status/.

Rows are agents (issuers / verifiers), columns are wallets. A wallet that adds
its own parametrize dimension gets one column per value, so gataca's DID
methods appear as "Gataca (jwk)" and "Gataca (ebsi)" rather than collapsing
into a single cell. Only the issuance and verification suites are charted;
install / onboarding / cleanup results stay in the per-wallet pytest reports.

A failing cell says *why* it failed. The flows tag their exceptions with a
category from a shared vocabulary ("[unroutable]", "[rejected]", ...). This
script takes it from the run's summary.json, which records the exception's own
category attribute (load_summary()); for runs without one it reads the tag out
of the pytest log, falls back to matching known message shapes for the flows
that have not adopted it, and prints a short reason under the cell's mark
(detailed view). An unrecognised failure still renders as a plain failed cell.
See FAILURE_CATEGORIES. A timeout, a setup failure, a lost session or a test
error is shown as "Inconclusive": no verdict either way. Setup failures and
lost sessions are ours, not the wallet's, so they are left out of the pass and
fail totals (counted()).

Rows and wallet columns with no pass in the whole run are left out, and
nothing on the page names them; every figure still counts them, and each
collection says how many of its test cases are left out. visible_layout()
applies that rule once for every renderer. The page has one matrix across
collections, with one column set. data.json and the history keep every cell;
the history's figures are recounted from its stored cells (run_tally()).

Where the flow broke down places each non-passing cell one step on from the
furthest step its test recorded (summary.json "stage", read by load_summary()),
not at a fixed step per reason; see flow_step().

A green cell that only went green on a retry says so too: pytest-rerunfailures
records every attempt, and "passes" and "passes on the third try" are not the
same finding.

The detailed view adds each wallet's build under its matrix column header, and under the matrix
the devices the wallets ran on (from the app_info.json each wallet's run already writes).

The authored blocks at the foot of the page (credits / how to read it /
questions) are content, not code: they live in .report_info.json inside the output
directory, alongside index.html and icons/. That file is gitignored so the
wording stays out of versioning; report_info.example.json beside it documents
the shape. Missing file means the report renders without the info blocks. The
reason key is *generated* rather than authored, so it can never describe a
category the matrix does not show.

Each run is recorded in .report_history.json in the output directory: a short
entry with the tallies, the reasons, and the build and device each wallet was
tested on. The page marks every cell that reads differently from the previous
recorded run.

Normally one generate adds one entry. --backfill instead scans for past runs
and records all of them first, which is how a history gets started from an
archive that predates this file. Runs are judged by what they chart, not by
what files they hold: --min-cells keeps single-wallet debug runs and half
runs out, since one of those beside a full run reads as a collapse.

The strip of past runs lists only the runs that changed something — the
passing count moved, the run covered a wallet or agent the one before it did
not, or a wallet shipped a new build. Runs that repeated the previous result
are counted at the foot instead, apart from the runs older than the oldest
row shown. A build change counts even when the version
name is unchanged, because it often is: hovi shipped 29 -> 34 as 1.3.0 both
times. The
file is dot-prefixed and gitignored like the info file, so it is never pushed
to the public site; being ignored is also what keeps git checkouts from
touching it. HISTORY_LIMIT bounds how many runs it keeps.

The JSON twin (data.json) carries all of this: each cell is an object with
"outcome", "reason", "detail", "stage", "steps", "attempts", "flaky" and "change" rather than a
bare outcome string, and the top level gains "reason_counts", "flaky_cells",
"wallet_info", "compared_to", "change_counts", "agent_groups" and
"agent_types".

Usage:
    python generate_report.py reports/2026-05-04_10-13-21
    python generate_report.py reports/<run> --embed-icons
    python generate_report.py reports/<run> --output some/dir
    python generate_report.py reports/<run> --info other/info.json
    python generate_report.py reports/<run> --no-info
    python generate_report.py reports/<run> --no-history
    python generate_report.py reports/<run> --no-tag-fetch
    python generate_report.py reports/<run> --backfill
    python generate_report.py reports/<run> --backfill --scan other/reports
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from base import progress
from base.redact import redact, redact_json

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_OUTPUT = REPO_ROOT / "status"
# Explanatory-block content, read from the output directory. It is site content
# like icons/ and index.html, so it lives with the published site rather than
# here. The live copy is dot-prefixed and gitignored so the wording is not
# versioned; the template beside it is, so the shape stays documented.
INFO_FILENAME = ".report_info.json"
INFO_TEMPLATE = "report_info.example.json"

# Run history, kept beside the info file and treated the same way: it lives
# with the published site but is dot-prefixed and gitignored, so it is never
# pushed to the public repo. Being ignored is also what makes it durable —
# git checkouts, pulls and branch switches leave it alone. A fresh clone on
# another machine starts with no history, which is the accepted trade-off for
# keeping raw per-run metadata unpublished.
HISTORY_FILENAME = ".report_history.json"
HISTORY_LIMIT = 30
# How many past runs the on-page strip shows. The file keeps more than the
# page displays, so the record outlives the summary.
HISTORY_SHOWN = 8

OUTCOME_RANK = {None: 0, "Passed": 1, "Skipped": 2, "Error": 3, "Failed": 4}
# Outcomes that count towards every "x of y" on the page. A skipped test is not a result.
COUNTED_OUTCOMES = ("Passed", "Failed", "Error")

# The page's colours, declared once. The CSS :root block is generated from this dict and the
# status glyphs below take their fills from it, so the two cannot drift apart. The first group
# is from findynet.fi; the status colours are our own (>= 4.5:1 on white).
TOKENS = {
    "ink": "#282539",
    "ink-strong": "#0b064d",
    "brand": "#0901b9",
    "band": "#ebf9fd",
    "cyan": "#8de4fe",
    "muted": "#5d5a70",
    "line": "#e3e2ea",
    "line-strong": "#c9c7d6",
    "track": "#e4e3ec",
    "bg": "#ffffff",
    "pass": "#0f7b45",
    "pass-tint": "#e2f3e9",
    "fail": "#c23a22",
    # Amber is reserved for the outage mark (a night most test cases ended in an error).
    "incon": "#a35f00",
    # Grey for "no verdict" segments in the history bars (about 3.3:1 on white).
    "none": "#8f8ca3",
    # Testing-tool update marks and notes (findynet's muted steel); no status meaning.
    "note": "#41729f",
    # findynet deep navy: link hover and the switch's hovered on-state.
    "brand-hover": "#0b064d",
}
TOKENS_CSS = ":root {\n" + "".join(f"  --{k}: {v};\n" for k, v in TOKENS.items()) + "}\n"

# THE BLOCKED SWITCH (it governs "Not delivered" too: a Failed cell of category "unroutable", any
# role). A verification that failed with no_match / nothing_to_present while no
# issuance of that credential type passed in the same wallet is "Blocked": grey, no verdict on the
# wallet or the verifier. True = it counts in the total like Inconclusive (not as a pass) and the
# history bars show it grey. False = it counts in no figure, like a test stopped by the testing
# side (it is still drawn, and the overview still names how many there are).
BLOCKED_COUNTS = True

# A cell is shown in one of three states. Passes are the news, so they carry the weight (a
# filled mark on a tinted cell); failures recede to a thin cross. "Inconclusive" covers the
# cells that reached no verdict: a test error, a timeout (the wallet was still working), a
# setup failure or a lost session. The three differ in shape, so colour is never the only cue.
INCONCLUSIVE_REASONS = ("processing", "setup", "lost_session")

# Inline SVG status glyphs: they render identically across platforms (no emoji font). The
# width/height attributes keep them sized even if the stylesheet does not load.
SVG_PASS = (
    '<svg class="g g-pass" width="18" height="18" viewBox="0 0 20 20" role="img" '
    'aria-label="Passed">'
    f'<circle cx="10" cy="10" r="10" fill="{TOKENS["pass"]}"/>'
    '<path d="M5.6 10.3l2.9 2.9 6-6.3" fill="none" stroke="#fff" stroke-width="2.2" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
SVG_FAIL = (
    '<svg class="g g-fail" width="12" height="12" viewBox="0 0 12 12" role="img" '
    'aria-label="Failed">'
    f'<path d="M1.5 1.5l9 9M10.5 1.5l-9 9" fill="none" stroke="{TOKENS["fail"]}" '
    'stroke-width="2" stroke-linecap="round"/></svg>'
)
SVG_INCON = (
    '<svg class="g g-incon" width="16" height="16" viewBox="0 0 16 16" role="img" '
    'aria-label="Inconclusive">'
    f'<circle cx="8" cy="8" r="7" fill="none" stroke="{TOKENS["muted"]}" stroke-width="2"/>'
    f'<path d="M6.1 6.2a1.95 1.95 0 1 1 2.8 1.75c-.55.28-.9.68-.9 1.3v.35" fill="none" '
    f'stroke="{TOKENS["muted"]}" stroke-width="1.6" stroke-linecap="round"/>'
    f'<circle cx="8" cy="11.7" r="0.95" fill="{TOKENS["muted"]}"/></svg>'
)
SVG_SKIP = (
    '<svg class="g g-skip" width="18" height="18" viewBox="0 0 20 20" role="img" '
    'aria-label="Skipped">'
    f'<circle cx="10" cy="10" r="2.4" fill="{TOKENS["muted"]}"/></svg>'
)
SVG_NONE = (
    '<svg class="g g-none" width="18" height="18" viewBox="0 0 20 20" role="img" '
    'aria-label="No test">'
    f'<circle cx="10" cy="10" r="2.4" fill="{TOKENS["muted"]}"/></svg>'
)
# A failure of the test framework itself (setup, lost session): shown, but left out of every
# figure. An empty dashed ring, so it cannot pass for Inconclusive, which is counted.
SVG_UNCOUNTED = (
    '<svg class="g g-uncounted" width="14" height="14" viewBox="0 0 14 14" role="img" '
    'aria-label="Not counted">'
    f'<circle cx="7" cy="7" r="6.25" fill="none" stroke="{TOKENS["muted"]}" stroke-width="1.5" '
    'stroke-dasharray="3 2.2"/></svg>'
)
# Blocked: a filled pale disc with a short grey bar ("no entry"). Grey like the other no-verdict
# states, a different shape from both.
SVG_BLOCKED = (
    '<svg class="g g-blocked" width="14" height="14" viewBox="0 0 14 14" role="img" '
    'aria-label="Blocked">'
    f'<circle cx="7" cy="7" r="7" fill="{TOKENS["track"]}"/>'
    f'<path d="M3 7h8" fill="none" stroke="{TOKENS["muted"]}" stroke-width="2"/></svg>'
)
# Not delivered shares the Blocked glyph (both: no verdict, because of something before the test
# got to a verdict) and has its own label.
SVG_UNDELIVERED = SVG_BLOCKED.replace('aria-label="Blocked"', 'aria-label="Not delivered"')
STATE_SVG = {"pass": SVG_PASS, "fail": SVG_FAIL, "incon": SVG_INCON, "skip": SVG_SKIP,
             "none": SVG_NONE, "uncounted": SVG_UNCOUNTED, "blocked": SVG_BLOCKED,
             "undelivered": SVG_UNDELIVERED}
STATE_LABEL = {"pass": "Passed", "fail": "Failed", "incon": "Inconclusive", "skip": "Skipped",
               "none": "No test", "uncounted": "Not counted", "blocked": "Blocked",
               "undelivered": "Not delivered"}


def display_state(cell: Optional[dict], blocked=False) -> str:
    """The display state of one cell: "pass", "fail", "incon", "skip" or "none", and "blocked" or
    "undelivered" for a failed cell the caller found so (ReportRun.blocked / .kind; it needs the
    whole run). `blocked` is False, True (blocked) or the kind string."""
    outcome = (cell or {}).get("outcome")
    if outcome == "Passed":
        return "pass"
    if blocked and outcome == "Failed":
        return blocked if isinstance(blocked, str) else "blocked"
    if outcome == "Error":
        return "incon"
    if outcome == "Failed":
        return "incon" if cell.get("reason") in INCONCLUSIVE_REASONS else "fail"
    if outcome == "Skipped":
        return "skip"
    return "none"

# Glyphs a report_info.json link may reference by name via its "icon" key.
# The path data lives here so the JSON file stays readable prose.
LINK_ICONS = {
    "github": (
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/></svg>'
    ),
}

# Schemes accepted for report_info.json link hrefs. The file is trusted repo
# content, but the report is published, so anything else is dropped rather than
# emitted into a public page.
SAFE_LINK_SCHEMES = ("http://", "https://", "mailto:")

JSONBLOB_RE = re.compile(r'data-jsonblob="([^"]+)"')

# Matches a parametrized interop test id, e.g.
#   wallets/hovi/tests/test_credential_issuance.py::test_credential_issuance[
#       authbound_issuer/credential_issuance-hovi]
#
# A wallet may add its own parametrize dimension on top of the shared
# issuer/case/driver ones — gataca runs each case once per DID method, giving
# ids that end "-gataca-jwk" / "-gataca-ebsi". The trailing token after the
# wallet name is captured as "variant" and gets its own matrix column, so a
# method that passes is not hidden behind one that fails. "case" is lazy so it
# stops at the first occurrence of the wallet name rather than swallowing it.
TESTID_RE = re.compile(
    r"wallets/(?P<wallet>[^/]+)/tests/test_credential_(?P<flow>issuance|verification)\.py"
    r"::test_credential_(?:issuance|verification)\["
    r"(?P<agent>[^/\]]+)/(?P<case>.+?)-(?P=wallet)"
    r"(?:-(?P<variant>[^\]]+))?\]"
)

# ---------------------------------------------------------------------------
# Failure reasons
# ---------------------------------------------------------------------------
# A red cell that only says "Failed" is not an actionable finding: "your URL
# never reached this wallet" and "this wallet rejected your credential" point
# at opposite parties. These are the shared outcome names the flows already
# raise, plus "setup" for the case where the test itself fell over.
#
# label       shown in the reason key under the matrix
# short       the caption printed inside a matrix cell (kept narrow on purpose)
# description the key entry; written for a reader choosing between providers
FAILURE_CATEGORIES = {
    "unroutable": {
        "stage": "deliver",
        "label": "Not delivered",
        "short": "not delivered",
        "description": "The link never reached the wallet: no app on the phone opens the URL "
                       "the issuer or verifier handed out, so the wallet never saw the offer or "
                       "request. No verdict on the wallet or the service.",
    },
    "rejected": {
        "stage": "accept",
        "label": "Rejected",
        "short": "rejected",
        "description": "The flow ended on an error after the wallet received the offer or "
                       "request. The error can come from the wallet, the issuer or the "
                       "verifier; the tooltip quotes it.",
    },
    "no_match": {
        "stage": "match",
        "label": "No match",
        "short": "no match",
        "description": "The wallet showed the request and said it holds no credential that "
                       "satisfies it, although it received a credential of that type in this "
                       "run.",
    },
    "nothing_to_present": {
        "stage": "match",
        "label": "Nothing to present",
        "short": "nothing held",
        "description": "Verification ran against a wallet holding no suitable credential, "
                       "so there was nothing to share.",
    },
    "not_stored": {
        "stage": "keep",
        "label": "Not stored",
        "short": "not stored",
        "description": "The wallet accepted the credential, but its credential count never "
                       "moved — nothing was kept.",
    },
    "dismissed": {
        "stage": "present",
        "label": "Dismissed",
        "short": "dismissed",
        "description": "The wallet returned to its home screen without ever offering "
                       "anything to accept or share.",
    },
    "absent": {
        "stage": "open",
        "label": "Absent",
        "short": "absent",
        "description": "The wallet never came to the foreground.",
    },
    "processing": {
        "stage": "present",
        "label": "Timed out",
        "short": "timed out",
        "description": "Neither a success nor an error appeared before the wait ran out: the "
                       "wallet was still working, or was in front on a screen the test does not "
                       "recognise. No verdict either way.",
    },
    "prompt_loop": {
        "stage": "present",
        "label": "Prompt loop",
        "short": "prompt loop",
        "description": "The wallet kept asking for the same confirmation or authentication. "
                       "Every prompt was answered and a new one appeared at once, so the flow "
                       "never moved on.",
    },
    "crashed": {
        # No fixed stage: a crash can happen at any point in the flow.
        "stage": None,
        "label": "Crashed",
        "short": "crashed",
        "description": "The wallet app crashed or stopped responding while handling the offer "
                       "or request. Android showed its crash or not-responding dialog.",
    },
    "lost_session": {
        # Ours, not the wallet's: kept apart so it is never read as a finding about a vendor.
        "stage": None,
        "label": "Session lost",
        "short": "session lost",
        "description": "The testing side lost its connection to the device mid-test. The cell "
                       "says nothing about interoperability. It counts in no figure.",
    },
    "setup": {
        # No stage: raised before or during a flow, but always ours, so it is kept off the flow
        # diagram (OFF_FLOW_REASONS) wherever the trail got to.
        "stage": None,
        "label": "Framework or setup",
        "short": "setup",
        "description": "Something on the testing side stopped the test, before or during the "
                       "flow: missing configuration, a device PIN or fingerprint prompt the tests "
                       "cannot answer, a wallet that needs manual onboarding first, or the "
                       "framework itself failing. The cell says nothing about interoperability. "
                       "It counts in no figure.",
    },
}

# How a cell differs from the compared run. Set by annotate_changes(); a cell that reads the same
# as last time gets no note. The words hold for every display state: "did not pass" covers both
# Failed and Inconclusive, so no tooltip contradicts a "?" cell.
#
# label      the key entry's heading
# tooltip    the line appended to the cell's own tooltip; {date} is the compared run's day
CHANGES = {
    "broke": {
        "glyph": "\u25bc",  # it used to pass
        "label": "Stopped passing",
        "tooltip": "Stopped passing: it passed in the run of {date}.",
    },
    "fixed": {
        "glyph": "\u25b2",  # it used to not pass
        "label": "Started passing",
        "tooltip": "Started passing: it did not pass in the run of {date}.",
    },
    "reason": {
        "glyph": "",
        "label": "Reason changed",
        "tooltip": "Did not pass in either run; the reason changed",
        # When the earlier run recorded no reason, nothing says that it changed.
        "tooltip_unknown": "Did not pass in either run; no reason was recorded then.",
    },
    "new": {
        "glyph": "",
        "label": "First result",
        "tooltip": "First result for this pair.",
    },
}

# The flow both suites share, generalised to the steps a wallet must get
# through. Every failure category names the step it stopped at (see "stage"
# above), so the diagram and the cell captions cannot disagree — they are the
# same data read two ways.
#
# caption spells out what the step means in each suite where the two differ;
# the wording is what a reader needs to place a red cell on the line.
# label and caption may be one string, or a per-suite dict where the two
# flows genuinely differ — an issuance link carries an offer, a verification
# link carries a request, and saying so beats one wording that fits neither.
# "suites" limits a step to the flows it belongs to; a flow that has no such
# step simply does not draw it.
_STAGE_TEXT = dict((
    ("deliver", {
        "label": {"issuance": "Offer link delivered",
                  "verification": "Request link delivered"},
        "caption": {"issuance": "the issuer's URL reaches the wallet",
                    "verification": "the verifier's URL reaches the wallet"},
    }),
    ("open", {
        "label": "Wallet opens",
        "caption": "the app comes to the foreground",
    }),
    ("present", {
        "label": {"issuance": "Offer shown", "verification": "Request shown"},
        "caption": {"issuance": "the wallet displays what is on offer",
                    "verification": "the wallet displays what is asked of it"},
    }),
    ("match", {
        "label": "Matching credential found",
        "caption": "the wallet finds a credential it holds that satisfies the request",
        # Issuance has nothing to match against: the credential is inbound.
        "suites": ("verification",),
    }),
    ("accept", {
        # What the stage measures: a cell reaches it only once the wallet confirms, so a tap on
        # Accept followed by an error stops here too.
        "label": {"issuance": "Accepted without error", "verification": "Approved without error"},
        "caption": {"issuance": "the user accepts the credential, and saving it goes through "
                                "without an error",
                    "verification": "the user approves sharing, and sending the presentation goes "
                                    "through without an error"},
    }),
    ("keep", {
        "label": {"issuance": "Credential stored", "verification": "Presentation shared"},
        "caption": {"issuance": "the wallet's credential count moves",
                    "verification": "the presentation reaches the verifier"},
    }),
))

# The keys are the progress trail's own (base/progress.py), so the diagram and what a
# flow records cannot drift apart: a stage added there without a label here fails at
# import rather than silently disappearing from the diagram.
FLOW_STAGES = tuple((key, _STAGE_TEXT[key]) for key in progress.STAGES)

SUITES = (("issuance", "Issuance"), ("verification", "Verification"))


def stage_text(meta: dict, field: str, suite: str) -> str:
    """One stage's label or caption for a given suite.

    Accepts a plain string for the steps that read the same either way, or a
    per-suite dict for the ones that do not.
    """
    value = meta.get(field, "")
    if isinstance(value, dict):
        return value.get(suite, "")
    return value


def stage_applies(meta: dict, suite: str) -> bool:
    """Whether a step is part of this suite's flow at all."""
    return suite in meta.get("suites", tuple(k for k, _ in SUITES))


# The steps each suite's flow line draws, in order: FLOW_STAGES with the suite's own subset.
SUITE_STEPS = {suite: [key for key, meta in FLOW_STAGES if stage_applies(meta, suite)]
               for suite, _ in SUITES}
# Reasons that always stop at "Matching credential found", whatever stage the run recorded: the
# wallet can log `match` before saying it holds nothing, and one step on from there would put the
# stop past the step where it failed.
MATCH_REASONS = ("no_match", "nothing_to_present")

# Failures that are ours, not the wallet's. They stay off the flow diagram however far the trail
# got: drawing a lost Appium session at "Wallet opens" would publish it as a finding about the
# vendor, which is what keeping them apart is for. A crash is the wallet's, so a measured stage
# places it — that is exactly where it crashed.
# The same reasons are kept out of the pass and fail totals (see `collect`).
OFF_FLOW_REASONS = ("setup", "lost_session")


# Blocked is not a recorded category: it is derived from a no-match cell and the same run's
# issuance passes (ReportRun.blocked). Its text lives here, next to the categories it comes from.
BLOCKED_META = {
    "label": "Blocked",
    "short": "blocked",
    "description": "The wallet had no credential of the requested type to present, because its "
                   "issuance of that type did not pass in this run. No verdict on the wallet or "
                   "the verifier.",
}


def blocked_tip(ctype: tuple) -> str:
    """The Blocked cell's tooltip sentence, for its (type key, typed)."""
    key, typed = ctype
    what = key if typed else f"credential from the {key}"
    return (f"Blocked: the wallet held no {what} to present, because its issuance of that type "
            "did not pass in this run. No verdict on the wallet or the verifier.")


BLOCKED_KEY_TEXT = ("the test case could not run to a verdict. Either the wallet had no "
                    "credential of the requested type, because its issuance of that type did "
                    "not pass in this run, or the offer or request link never reached the "
                    "wallet. No verdict on the wallet, the issuer or the verifier.")


def undelivered_tip(flow: str) -> str:
    """The Not delivered cell's tooltip sentence (the recorded detail follows it)."""
    link, service = ("offer", "issuer") if flow == "issuance" else ("request", "verifier")
    return (f"Not delivered: the {link} link never reached the wallet, because no app on the "
            f"phone opens it. No verdict on the wallet or the {service}.")


def reason_meta(reason: str) -> dict:
    """The text of a reason: a recorded category, or "blocked"."""
    return BLOCKED_META if reason == "blocked" else FAILURE_CATEGORIES[reason]


def counted(outcome: Optional[str], reason: Optional[str]) -> bool:
    """Whether a cell counts in the pass and fail totals: not when the framework, not the
    wallet, failed it."""
    return not (outcome in ("Failed", "Error") and reason in OFF_FLOW_REASONS)


def stopped_after(completed: str, suite: str) -> str:
    """The stage a cell stopped at, given the last one its flow completed.

    The trail records what *completed*; the diagram draws where a cell *stopped*, which is the
    next step of this suite's own flow — issuance has no "match". A failure after the final stage
    stays on it.
    """
    order = SUITE_STEPS[suite]
    done = progress.STAGES.index(completed)
    later = [key for key in order if progress.STAGES.index(key) > done]
    return later[0] if later else order[-1]


def flow_step(cell: dict, suite: str) -> Optional[str]:
    """The step a non-passing cell stopped at on its suite's flow line, or None for off the line.

    The run records the furthest step each test completed (summary.json "stage", kept on the cell
    by make_cell), so the flow stopped at the step after it (stopped_after); a stop recorded at
    the last step stays there. Without a recorded stage the reason's own step is used. Our own
    failures (OFF_FLOW_REASONS), and a cell with neither a stage nor a placed reason, are left off
    the line.
    """
    steps = SUITE_STEPS.get(suite) or []
    reason = cell.get("reason")
    if reason in OFF_FLOW_REASONS:
        return None
    if reason in MATCH_REASONS and "match" in steps:
        return "match"
    stage = cell.get("stage")
    if stage in progress.STAGES and steps:
        return stopped_after(stage, suite)
    fallback = FAILURE_CATEGORIES.get(reason, {}).get("stage") if reason else None
    return fallback if fallback in steps else None


# Precedence when several test cases share one matrix cell. Highest wins, in
# the same spirit as OUTCOME_RANK: prefer the reason that names a concrete
# party. "unroutable" tops the list because it is the most definitive — the
# flow never started. "setup" sits at the bottom: a real interop reason from
# a sibling case is always worth more than our own setup falling over.
CATEGORY_RANK = {
    None: 0, "lost_session": 5, "setup": 10, "processing": 20, "absent": 30,
    "dismissed": 35, "prompt_loop": 38, "not_stored": 40, "nothing_to_present": 45,
    "no_match": 50, "rejected": 60, "crashed": 65, "unroutable": 70,
}

# The flows tag their exceptions with the category in brackets, e.g.
#   base.outcome.FlowFailure: [unroutable] [credential_flow] Could not deliver...
#   AssertionError: [not_stored] Credential 'x' from 'y' did not...
# Only a bracket immediately after the exception name counts, and only when the
# word is one we know: several messages carry a *flow* name in brackets
# ("[credential_flow]", "[after consent]") which must never be read as a
# category.
TYPED_CATEGORY_RE = re.compile(
    r"^[\w.]*(?:Error|Exception|Failure|Failed):\s*\[([a-z_]+)\]"
)

# The old name of a category, read from old runs (summary.json, report text, history) and
# nowhere else: the only place the old name may still appear. New runs write the new name.
CATEGORY_ALIASES = {"harness": "setup"}


def canonical_category(name):
    """The current name of a category, given a current or an old one."""
    return CATEGORY_ALIASES.get(name, name)


def _typed_category(text: str):
    """The known category a typed headline names, as (match, canonical name), else (None, None)."""
    typed = TYPED_CATEGORY_RE.match(text)
    if typed:
        name = canonical_category(typed.group(1))
        if name in FAILURE_CATEGORIES:
            return typed, name
    return None, None


# The flow's own name, which follows the category: "[credential_flow]". Only dropped from a
# tooltip when it directly follows a known category (see `_detail`).
FLOW_TAG_RE = re.compile(r"\[[a-z_]+\]\s*")

# The exception headline inside a pytest failure block: a line starting with
# "E" whose text opens with an exception class or a bare assert. Skips the
# stack frames, source echo and assertion diffs that also carry the E prefix.
EXC_LINE_RE = re.compile(r"^E\s+((?:[\w.]*(?:Error|Exception|Failure|Failed)\b|assert\s).*)$")

# Fallback for flows that have not adopted the typed exception yet. Matched
# against the exception headlines only, never the whole log — captured log
# output is full of the word "error" and matching it wholesale mislabels cells.
#
# Order matters: the first hit wins, so the specific phrasings come before the
# catch-all "the wallet showed an error" ones. Message text becoming a contract
# is the known cost of reading this out of prose, which is why a category from
# the run's summary.json (see load_summary) always wins over these. A regex
# cannot read negation — "neither the success nor the error screen appeared"
# matches the `rejected` pattern below. The wrapper messages ("Credential
# issuance failed for 'x': <wallet's error text>") land in `rejected` too: the
# flow only raises them after reading an error screen.
#
# Every entry is one alternative and carries exactly one tag comment:
#   # third-party        text Android/Appium/Selenium writes, not us
#   # old runs           a message our own code wrote before the wallet raised
#                        typed failures; archived runs and `--backfill` need it
#                        to regenerate as they did
#   # pending: <wallet>  a wallet that still raises it untyped today
# base/tests/test_report_pattern_ratchet.py enforces this: a `# pending:` wallet
# that gains a screens.py must be re-tagged `# old runs` or deleted, and
# `# old runs` can only shrink. New entries for our own messages are not
# accepted: type the failure at the raise site instead.
REASON_PATTERNS = (
    ("unroutable", r"Activity not started, unable to resolve Intent"),   # third-party
    ("no_match", r"No matching credentials"),                            # old runs
    ("nothing_to_present", r"does not have the cards required"),         # old runs
    ("dismissed", r"returned to (?:its )?home (?:screen )?without"),     # old runs
    ("setup", r"Active DID is "),                                       # old runs
    ("processing", r"No offer/error/home screen after"),                 # old runs
    ("processing", r"No success/home screen after"),                     # old runs
    ("processing", r"^selenium\.common\.exceptions\.TimeoutException"),  # third-party
    ("rejected", r"error dialog"),                                       # old runs
    ("rejected", r"error screen"),                                       # old runs
    ("rejected", r"was rejected"),                                       # old runs
    ("rejected", r"Credential issuance failed"),                         # old runs
    ("rejected", r"Verification failed for"),                            # old runs
    ("not_stored", r"^assert\s"),                                        # old runs
)

# Trailing marker the rerun plugin reads; noise in a published tooltip.
NO_RETRY_RE = re.compile(r"\s*\[no_retry\]\s*$")
DETAIL_MAX = 200


def exception_headlines(log: str) -> list:
    """The exception lines of a pytest failure block, outermost first."""
    return [m.group(1).strip() for m in
            (EXC_LINE_RE.match(line) for line in log.splitlines()) if m]


def classify_failure(log: Optional[str]):
    """Work out *why* a test failed. Returns (category, detail headline).

    Prefers the category the flow tagged onto its exception; falls back to
    matching known message shapes. Either may come back None — an unclassified
    failure renders as a plain red cell, which is what the report did for every
    failure before this existed.
    """
    if not log:
        return None, ""
    headlines = exception_headlines(redact(html.unescape(log)))
    if not headlines:
        return None, ""

    # The detail shown is the line that justified the reason, not simply the
    # first one. A chained traceback leads with the low-level cause (an Appium
    # WebDriverException, say) and ends with the flow's own diagnosis, which is
    # the sentence worth publishing.
    for headline in headlines:
        typed, name = _typed_category(headline)
        if typed:
            return name, _detail(headline)

    for category, pattern in REASON_PATTERNS:
        for headline in headlines:
            if re.search(pattern, headline, re.IGNORECASE):
                return category, _detail(headline)
    return None, _detail(headlines[0])


def _detail(headline: str) -> str:
    """Tidy one exception headline for a tooltip.

    A typed headline loses its exception class, its `[category]` tag and at most one `[flow]`
    tag before the length cut: the cell already names the category, and the ~45 characters they
    take are better spent on the wallet's own words. An untyped headline is kept as it is,
    because there the class is often the only signal and nothing marks a bracket as a flow name.
    """
    text = NO_RETRY_RE.sub("", headline).strip()
    typed, _ = _typed_category(text)
    if typed:
        rest = text[typed.end():].lstrip()
        flow = FLOW_TAG_RE.match(rest)
        rest = rest[flow.end():] if flow else rest
        text = rest.strip() or text
    if len(text) > DETAIL_MAX:
        text = text[:DETAIL_MAX - 1].rstrip() + "\u2026"
    return text


def load_app_info(wallet_dir: Path) -> dict:
    """Per-wallet build and device facts, written by the run itself.

    A matrix without versions is hard to act on: "hovi fails" means nothing
    without "hovi 1.3.0 (34), on a moto g24 running Android 14". Missing or
    unreadable files are not fatal — the column just renders without them.
    """
    path = wallet_dir / "app_info.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"note: ignoring unreadable {path}: {exc}", file=sys.stderr)
        return {}
    return redact_json(data) if isinstance(data, dict) else {}


def version_label(info: dict) -> str:
    """Short build string for a column header, e.g. "1.3.0 (34)"."""
    name = str(info.get("version_name") or "").strip()
    code = str(info.get("version_code") or "").strip()
    if name and code:
        return f"{name} ({code})"
    return name or (f"build {code}" if code else "")


def resolve_run_dir(arg: str) -> Path:
    p = Path(arg)
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    if not p.is_dir():
        sys.exit(f"Run dir not found: {p}")
    return p


def load_pytest_html(report_html: Path) -> dict:
    text = report_html.read_text(encoding="utf-8", errors="replace")
    match = JSONBLOB_RE.search(text)
    if not match:
        return {"tests": {}}
    # Redacted on the way in, so no PIN or local path from an older run's tracebacks and logs can
    # reach the published page (see base/redact.py); newer runs are already clean.
    return redact_json(json.loads(html.unescape(match.group(1))))


def parse_test_id(test_id: str):
    """Split an interop test id into (wallet, flow, agent, case, variant).

    ``variant`` is None for wallets that only run the shared parametrize
    dimensions, and the extra trailing token otherwise ("jwk", "ebsi", ...).
    Returns None for ids this report does not chart — lifecycle tests such as
    test_install / test_onboarding / test_cleanup live in the per-wallet
    pytest-html reports only.
    """
    match = TESTID_RE.search(test_id)
    if not match:
        return None
    return match["wallet"], match["flow"], match["agent"], match["case"], match["variant"]


# Brand-specific name spellings that don't follow simple capitalization.
# Tokens not listed here are title-cased ("hovi_issuer" -> "Hovi Issuer").
DISPLAY_OVERRIDES = {"waltid": "walt.id", "eudiplo": "EUDIPLO", "eudi": "EUDI", "lpid": "LPID",
                     "pid": "PID", "mdoc": "mDoc", "mdl": "mDL", "sdjwt": "SD\u2011JWT", "ips": "IPS",
                     "igrant": "iGrant", "av": "AV"}

# Short collection names for the names of dropped-out agents, where two collections share a name.
# (An agent's name. A collection not listed here shows its full name.
COLLECTION_TAGS = {"FIDES Community": "FIDES", "EUDI credentials": "EUDI"}


def display_name(name: str) -> str:
    """Human-readable label for a wallet or agent key.

    Underscores become spaces and each token is capitalized, so
    "hovi_issuer" -> "Hovi Issuer" and "heidi" -> "Heidi". Tokens listed in
    DISPLAY_OVERRIDES keep their brand spelling ("waltid" -> "walt.id").
    Only affects displayed text — icon lookups and JSON keys use the raw name.
    """
    parts = [p for p in name.split("_") if p]
    return " ".join(DISPLAY_OVERRIDES.get(p, p.capitalize()) for p in parts)


def version_support(wallet: str, version: Optional[str] = None) -> str:
    """Whether the testing tool supports this version of the wallet: "supported",
    "unsupported" or "unknown". Placeholder: always "unknown", and the page renders nothing for
    it. Deferred plan (README, user rule of 2026-12-03): a tag line `wallet: <key> <version>`
    marks that version supported (the user also tags releases whose UI did not change, so support
    needs no code change); the newest version seen in the run then gets a mark by the build under
    its matrix column header, plus one note above the matrix."""
    return "unknown"


def column_key(wallet: str, variant: Optional[str]) -> str:
    """Identity of one matrix column: the wallet, or a wallet+variant pair."""
    return f"{wallet}-{variant}" if variant else wallet


def column_label(wallet: str, variant: Optional[str]) -> str:
    """Displayed column header, e.g. "Hovi" or "Gataca (jwk)".

    Variants keep their raw spelling — they are DID method names (jwk, ebsi)
    where lowercase is the correct form.
    """
    base = display_name(wallet)
    return f"{base} ({variant})" if variant else base


def is_wallet_dir(child: Path) -> bool:
    """True if a run subdirectory holds one wallet's results.

    A wallet that crashed before pytest could write report.html still leaves
    logs and screenshots behind. Recognising it by name lets the matrix show a
    "no data" column instead of dropping the wallet without a trace.
    """
    if not child.is_dir():
        return False
    return (child / "report.html").exists() or (REPO_ROOT / "wallets" / child.name).is_dir()


def load_summary(wallet_dir: Path) -> dict:
    """The run's own per-test records from summary.json, keyed by nodeid. {} when unavailable.

    summary.json holds the outcome category exactly as the flow raised it — the exception's
    `.category` attribute, read in the root conftest — so it is the sidecar this report's comments
    asked for, and a typed category from it never has to be parsed back out of prose. Runs from
    before it existed, and xdist runs (which do not write it), have none; those cells fall back to
    `classify_failure`, as every cell did before.
    """
    path = wallet_dir / "summary.json"
    if not path.exists():
        return {}
    try:
        tests = redact_json(json.loads(path.read_text(encoding="utf-8")).get("tests", []))
        if not isinstance(tests, list):
            raise TypeError(f"'tests' is {type(tests).__name__}, not a list")
        return {t["nodeid"]: t for t in tests
                if isinstance(t, dict) and isinstance(t.get("nodeid"), str)}
    except (ValueError, TypeError, OSError, AttributeError) as exc:
        # ValueError covers bad JSON and bad UTF-8 alike. One wallet's damaged file must cost
        # that wallet its typed reasons, never the whole report.
        print(f"note: ignoring unreadable {path}: {exc}", file=sys.stderr)
        return {}


def make_cell(recs: list, record: Optional[dict] = None) -> dict:
    """Fold one test id's attempts into the facts a matrix cell shows.

    pytest-rerunfailures records every attempt, so ``recs`` may hold two
    discarded reruns before the verdict. Only the last attempt decides the
    outcome, but the earlier ones are the difference between "passes" and
    "passes on the third try" — worth publishing, and invisible until now.

    ``record`` is this test's summary.json entry, when the run wrote one. Its category is what the
    flow asserted, so it wins over anything read out of the log; the log still supplies the detail
    line, which is the sentence a reader sees.
    """
    last = recs[-1] if recs else {}
    outcome = last.get("result")
    attempts = len(recs)
    reason, detail = (None, "")
    if outcome not in ("Passed", "Skipped", None):
        reason, detail = classify_failure(last.get("log"))
        typed = (record or {}).get("category")
        if isinstance(typed, str):
            typed = canonical_category(typed)
        if isinstance(typed, str) and typed in FAILURE_CATEGORIES:
            # When the prose agrees, its headline is the sentence that justified it. When it does
            # not, the log's line may be about something else entirely: a failed teardown gets
            # its own pytest-html record, so `last` can be an InvalidSessionId while summary.json
            # rightly keeps the call's verdict. The record's own line is the one that carried it.
            error = (record or {}).get("error")
            if (typed != reason or not detail) and isinstance(error, str) and error:
                detail = _detail(error)
            reason = typed
    # How far the flow got, when it recorded that (base/progress.py). The last stage *completed*,
    # not the one it stopped at; `stage_breakdown` works out the latter per suite. Absent for
    # passes, for runs without summary.json, and for flows that record no progress.
    stage, steps = None, []
    if outcome not in ("Passed", "Skipped", None) and record:
        if record.get("stage") in progress.STAGES:
            stage = record["stage"]
        if isinstance(record.get("steps"), list):
            steps = [str(x) for x in record["steps"]]
    return {
        "outcome": outcome,
        "reason": reason,
        "detail": detail,
        "stage": stage,
        "steps": steps,
        "attempts": attempts,
        # A pass that needed a retry. The wallet did interoperate, so the cell
        # stays green, but a reader deciding on a provider should see it.
        "flaky": outcome == "Passed" and attempts > 1,
    }


def merge_cells(existing: Optional[dict], incoming: dict) -> dict:
    """Combine two test cases that land in the same wallet x agent cell.

    Worst outcome wins, as before. When both carry the same outcome the more
    specific reason wins (CATEGORY_RANK) rather than the last one read —
    last-writer-wins would let test ordering decide what the report says.
    """
    if existing is None:
        return incoming
    rank_new = OUTCOME_RANK.get(incoming["outcome"], 0)
    rank_old = OUTCOME_RANK.get(existing["outcome"], 0)
    if rank_new > rank_old:
        merged = dict(incoming)
    elif rank_new < rank_old:
        merged = dict(existing)
    elif CATEGORY_RANK.get(incoming["reason"], 0) > CATEGORY_RANK.get(existing["reason"], 0):
        merged = dict(incoming)
    else:
        merged = dict(existing)
    merged["attempts"] = max(existing["attempts"], incoming["attempts"])
    merged["flaky"] = existing["flaky"] or incoming["flaky"]
    return merged


def collect(run_dir: Path) -> dict:
    # Keyed by column key ("hovi", "gataca-jwk"), not by wallet, so each
    # parametrize variant keeps its own results. Each value is a cell dict
    # from make_cell(), not a bare outcome string.
    issuance: dict[str, dict[str, dict]] = {}
    verification: dict[str, dict[str, dict]] = {}
    issuance_agents: set = set()
    verification_agents: set = set()
    totals = {"Passed": 0, "Failed": 0, "Error": 0, "Skipped": 0, "Framework": 0}
    # wallet -> variants seen in this run; empty set means "no extra dimension"
    variants: dict[str, set] = {}
    no_report: list = []
    wallet_order: list = []
    wallet_info: dict[str, dict] = {}

    for child in sorted(run_dir.iterdir()):
        if not is_wallet_dir(child):
            continue
        wallet = child.name
        wallet_order.append(wallet)
        variants.setdefault(wallet, set())
        # Read before the report check: a wallet that crashed before pytest
        # wrote report.html may still have recorded which build it installed.
        info = load_app_info(child)
        if info:
            wallet_info[wallet] = info

        report = child / "report.html"
        if not report.exists():
            no_report.append(wallet)
            continue

        data = load_pytest_html(report)
        summary = load_summary(child)
        for tid, recs in data.get("tests", {}).items():
            if isinstance(recs, dict):
                recs = [recs]
            elif not isinstance(recs, list) or not recs:
                continue
            parsed = parse_test_id(tid)
            if not parsed:
                continue
            _, flow, agent, _case, variant = parsed
            if variant:
                variants[wallet].add(variant)
            col = column_key(wallet, variant)
            if flow == "issuance":
                target, agents_set = issuance, issuance_agents
            else:
                target, agents_set = verification, verification_agents
            agents_set.add(agent)
            cell = make_cell(recs, summary.get(tid))
            if cell["stage"]:
                # Labels differ per suite ("Offer shown" / "Request shown"), and only here is the
                # suite known; the cell renderer is handed the finished phrase.
                cell["reached_label"] = stage_text(_STAGE_TEXT[cell["stage"]], "label", flow)
            bucket = target.setdefault(col, {})
            bucket[agent] = merge_cells(bucket.get(agent), cell)
            if not counted(cell["outcome"], cell["reason"]):
                # The cell still shows, labelled; a failure of the test framework itself is
                # not counted in the pass and fail totals.
                totals["Framework"] += 1
            elif cell["outcome"] in totals:
                totals[cell["outcome"]] += 1

    columns = []
    for wallet in wallet_order:
        for variant in (sorted(variants[wallet]) or [None]):
            columns.append({
                "key": column_key(wallet, variant),
                "wallet": wallet,
                "variant": variant,
                "label": column_label(wallet, variant),
                "no_report": wallet in no_report,
            })

    # Counted over cells rather than tests: the key under the matrix explains
    # what a reader can see, and a reader sees cells.
    reason_counts: dict = {}
    flaky_cells = 0
    for section in (issuance, verification):
        for agents in section.values():
            for cell in agents.values():
                if cell["reason"]:
                    reason_counts[cell["reason"]] = reason_counts.get(cell["reason"], 0) + 1
                if cell["flaky"]:
                    flaky_cells += 1

    return {
        "run_ts": run_dir.name,
        "columns": columns,
        # Column keys, in display order. Named "wallets" for continuity with
        # earlier runs, where every column was exactly one wallet.
        "wallets": [c["key"] for c in columns],
        "no_report": no_report,
        "issuance_agents": sorted(issuance_agents),
        "verification_agents": sorted(verification_agents),
        # Row -> provider group, from config/providers.json. Carried in data.json too, so the JSON
        # twin says which rows belong together without a reader needing the registry.
        "agent_groups": load_agent_groups(),
        # Row -> credential type {name, format, vct|doctype}, from the same registry. Rows in a
        # collection that carries types are grouped by type on the page.
        "agent_types": load_agent_types(),
        "issuance": issuance,
        "verification": verification,
        "totals": totals,
        "reason_counts": reason_counts,
        "flaky_cells": flaky_cells,
        "wallet_info": wallet_info,
    }


# ---------------------------------------------------------------------------
# Run history
# ---------------------------------------------------------------------------
# One matrix is a snapshot; the question a reader actually has is "what changed
# since last time". Each run appends a compact entry here — enough to tell what
# flipped and what was under test, not a second copy of the report.


def _history_cells(matrix: dict) -> dict:
    """The run's outcomes, flattened to the smallest form a diff needs.

    "Passed", or "Failed:rejected" — outcome and reason in one token, so a
    stored run stays small enough to keep thirty of them.
    """
    out = {}
    for section in ("issuance", "verification"):
        rows = {}
        for col, agents in matrix.get(section, {}).items():
            for agent, cell in agents.items():
                outcome = cell.get("outcome")
                if not outcome:
                    continue
                token = f"{outcome}:{cell['reason']}" if cell.get("reason") else outcome
                rows.setdefault(col, {})[agent] = token
        if rows:
            out[section] = rows
    return out


def history_entry(matrix: dict) -> dict:
    """The compact record of one run.

    Carries the metadata that makes a past result readable — which build of
    each wallet, on which device — because a tally alone cannot be re-checked
    later against the app it came from.
    """
    wallets = {}
    for wallet, info in (matrix.get("wallet_info") or {}).items():
        entry = {
            "version_name": info.get("version_name"),
            "version_code": info.get("version_code"),
            "package": info.get("package"),
            "device_name": info.get("device_name"),
            "platform": info.get("platform"),
            "platform_version": info.get("platform_version"),
        }
        if info.get("updated"):
            entry["updated_from"] = info.get("version_before")
            entry["updated_to"] = info.get("version_after")
        wallets[wallet] = {k: v for k, v in entry.items() if v not in (None, "")}
    return {
        "run_ts": matrix["run_ts"],
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "totals": dict(matrix.get("totals") or {}),
        "flaky_cells": matrix.get("flaky_cells", 0),
        "reason_counts": dict(matrix.get("reason_counts") or {}),
        "no_report": list(matrix.get("no_report") or []),
        "wallets": wallets,
        "cells": _history_cells(matrix),
    }


def load_history(path: Path) -> list:
    """Past run entries, oldest first. A missing or broken file is not fatal.

    History is a convenience layered on top of the report; refusing to publish
    because the log of previous runs got mangled would be the wrong trade. A
    damaged file is reported and set aside rather than silently overwritten.
    """
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return _set_aside(path, f"unreadable: {exc}")
    runs = data.get("runs") if isinstance(data, dict) else data
    if not isinstance(runs, list):
        return _set_aside(path, "unexpected shape")
    return [r for r in runs if isinstance(r, dict) and r.get("run_ts")]


def _set_aside(path: Path, why: str) -> list:
    """Move a damaged history out of the way and carry on with a fresh one.

    The run about to be recorded must not be blocked by a bad file, but the
    bad file is the only copy of everything before it — so it is renamed, not
    overwritten, and can be repaired by hand afterwards.
    """
    spoiled = path.with_name(path.name + ".corrupt")
    try:
        path.replace(spoiled)
        print(f"note: {path.name} is {why}; kept it as {spoiled.name} "
              f"and started a fresh history", file=sys.stderr)
    except OSError as exc:
        print(f"note: {path.name} is {why} and could not be set aside ({exc}); "
              f"it will be overwritten", file=sys.stderr)
    return []


def update_history(history: list, entry: dict, limit: int = HISTORY_LIMIT) -> list:
    """Fold this run into the history, oldest first, capped at ``limit``.

    Re-generating a report for a run already recorded replaces that entry
    rather than adding a duplicate, so re-running the script is safe.
    """
    kept = [r for r in history if r.get("run_ts") != entry["run_ts"]]
    kept.append(entry)
    # run_ts is the run directory name, which sorts chronologically by
    # construction ("2026-09-09_11-10-03").
    kept.sort(key=lambda r: str(r.get("run_ts")))
    return kept[-limit:] if limit and limit > 0 else kept


def write_history(path: Path, runs: list) -> None:
    """Save the history, replacing the file only once the new one is written.

    The history cannot be reconstructed from anywhere else, so an interrupted
    write must not be able to truncate it.
    """
    payload = {"version": 1, "runs": runs}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


# A run directory has to chart a real matrix to be worth recording. The
# archive is mostly single-wallet debug runs, and one of them charting four
# cells would sit in the history beside a full run as though the suite had
# collapsed that day.
DEFAULT_MIN_CELLS = 70


def charted_cells(matrix: dict) -> int:
    """How many wallet x agent cells a run actually produced."""
    return sum(len(agents)
               for section in ("issuance", "verification")
               for agents in matrix.get(section, {}).values())


def discover_runs(roots: list, min_cells: int):
    """Run directories worth recording, oldest first.

    Returns (kept, skipped) where each entry is (name, path, matrix, cells).
    Runs are judged by what they chart rather than by what files they have:
    a directory can hold eight report.html files and still contain no
    issuance or verification results at all.
    """
    candidates = {}
    for root in roots:
        if not root.is_dir():
            print(f"note: no such directory to scan: {root}", file=sys.stderr)
            continue
        for child in sorted(root.iterdir()):
            if child.is_dir():
                # Later roots win, so an explicitly named one overrides the
                # default when the same run appears in both.
                candidates[child.name] = child
    kept, skipped = [], []
    for name in sorted(candidates):
        path = candidates[name]
        try:
            matrix = collect(path)
        except Exception as exc:                      # noqa: BLE001 - one bad
            skipped.append((name, path, None, 0))     # run must not stop the scan
            print(f"note: could not read {path}: {exc}", file=sys.stderr)
            continue
        cells = charted_cells(matrix)
        (kept if cells >= min_cells else skipped).append((name, path, matrix, cells))
    return kept, skipped


def backfill_history(history: list, runs: list) -> list:
    """Record every discovered run, oldest first.

    Merged into the existing history rather than replacing it, so entries
    whose run directories have since been deleted survive a rescan.
    """
    for _name, _path, matrix, _cells in runs:
        history = update_history(history, history_entry(matrix))
    return history


def previous_run(history: list, run_ts: str) -> Optional[dict]:
    """The most recent recorded run before this one, if any."""
    earlier = [r for r in history if str(r.get("run_ts")) < str(run_ts)]
    return earlier[-1] if earlier else None


def annotate_changes(matrix: dict, previous: Optional[dict]) -> None:
    """Mark each cell with how it differs from the previous run, in place.

    Sets "change" on a cell to one of:
      broke        it passed last time and does not now
      fixed        it failed last time and passes now
      reason       it failed both times, for a different reason
      new          there is no previous result for this cell
    Cells that read the same as last time are left unmarked — the page should
    draw the eye to what moved, not to everything. A cell kept out of the pass
    and fail totals, now or last time, gets no broke/fixed mark either: a lost
    session after a pass did not newly fail, and a pass after one did not newly
    pass. Such a pair also gets "previous_uncounted" when it was the earlier run
    that did not count, so History compares like with like.
    """
    matrix["compared_to"] = previous.get("run_ts") if previous else None
    matrix["change_counts"] = {}
    if not previous:
        return
    counts = matrix["change_counts"]
    before = previous.get("cells") or {}
    for section in ("issuance", "verification"):
        prev_section = before.get(section) or {}
        for col, agents in matrix.get(section, {}).items():
            for agent, cell in agents.items():
                outcome = cell.get("outcome")
                if not outcome:
                    continue
                was = (prev_section.get(col) or {}).get(agent)
                if was is None:
                    cell["change"] = "new"
                    counts["new"] = counts.get("new", 0) + 1
                    continue
                was_outcome, _, was_reason = was.partition(":")
                was_reason = canonical_category(was_reason)
                passed_before = was_outcome == "Passed"
                passes_now = outcome == "Passed"
                counted_then = counted(was_outcome, was_reason)
                if not counted_then and was_outcome in COUNTED_OUTCOMES:
                    # Stopped by the testing side then: the page cannot compare this pair.
                    cell["previous_uncounted"] = True
                both_counted = counted(outcome, cell.get("reason")) and counted_then
                if passed_before and not passes_now:
                    if both_counted:
                        cell["change"] = "broke"
                        counts["broke"] = counts.get("broke", 0) + 1
                elif passes_now and not passed_before:
                    if both_counted:
                        cell["change"] = "fixed"
                        counts["fixed"] = counts.get("fixed", 0) + 1
                elif not passes_now and was_reason != (cell.get("reason") or ""):
                    cell["change"] = "reason"
                    counts["reason"] = counts.get("reason", 0) + 1
                    cell["previous_reason"] = was_reason or None


def hash_color(name: str) -> str:
    h = int(hashlib.md5(name.encode()).hexdigest(), 16)
    return f"hsl({h % 360}, 55%, 50%)"


def initials(name: str) -> str:
    parts = [p for p in name.split("_") if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return name[:2].upper()


def find_icon(name: str, role: str, output_dir: Path) -> Optional[Path]:
    base_dir = output_dir / "icons" / role
    candidates = [base_dir / f"{name}.png"]
    stripped = re.sub(r"_(pension|verifier|issuer)$", "", name)
    if stripped != name:
        candidates.append(base_dir / f"{stripped}.png")
    for c in candidates:
        if c.exists():
            return c
    return None


def icon_html(name: str, role: str, output_dir: Path, embed: bool) -> str:
    path = find_icon(name, role, output_dir)
    if path is not None:
        if embed:
            b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            src = f"data:image/png;base64,{b64}"
        else:
            src = f"icons/{role}/{path.name}"
        return f'<img class="icon" src="{html.escape(src, quote=True)}" alt="" />'
    return (
        f'<span class="icon badge" style="background:{hash_color(name)}">'
        f'{html.escape(initials(name))}</span>'
    )


CSS = """
/* View switching: pure CSS, no script. A shown element keeps its natural display. */
body:not(:has(#view-detail:checked)) .detail-only { display: none !important; }
body:has(#view-detail:checked) .summary-only { display: none !important; }
.m-only { display: none; }

/* Base */
*, *::before, *::after { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: "Helvetica Neue", Helvetica, Arial, system-ui, sans-serif;
  font-size: 14px;
  line-height: 1.5;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}
:target, [id] { scroll-margin-top: 112px; }
h1, h2, h3, h4, p, ul, ol, dl, dd, figure { margin: 0; }
ul, ol { padding: 0; list-style: none; }
table { border-collapse: collapse; border-spacing: 0; }
th, td { text-align: left; vertical-align: top; }
th { font-weight: 400; }
img, svg { vertical-align: middle; }
strong { font-weight: 700; }

/* Links */
a { color: var(--brand); text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 3px; cursor: pointer; }
a:visited { color: var(--brand); }
a:hover { color: var(--brand-hover); text-decoration-thickness: 2px; }
a:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: 2px; text-decoration-thickness: 2px; }
:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.repo-link { display: inline-flex; align-items: center; gap: 4px; font-size: 14px; }
.repo-link svg { width: 14px; height: 14px; fill: currentColor; flex: none; }
.repo-link span { text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 3px; }
.repo-link:hover span, .repo-link:focus-visible span { text-decoration-thickness: 2px; }

.wrap { max-width: 1120px; margin: 0 auto; padding-left: 32px; padding-right: 32px; }
.sr-only {
  position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0;
  overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0;
}
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
p.caption { font-size: 12px; color: var(--muted); }
.none { color: var(--muted); }
.empty { color: var(--muted); }
.sep { color: var(--muted); }

/* Numbers */
.stat { color: var(--ink); }
.stat .pct { font-weight: 700; color: var(--ink-strong); font-variant-numeric: tabular-nums; }
.stat .frac { font-weight: 400; color: var(--ink); }
.stat .pct + .frac, .stat .pct ~ .frac { color: var(--muted); }
.hist td.coll .pct, .run-bar .pct { display: inline-block; min-width: 4ch; text-align: right; }

/* Icons */
.icon { width: 20px; height: 20px; border-radius: 4px; flex: none; object-fit: contain; }
span.icon.badge {
  display: inline-flex; align-items: center; justify-content: center;
  color: #fff; font-size: 10px; font-weight: 700; line-height: 1;
}

/* Bars */
.bar { display: inline-block; position: relative; height: 8px; width: 160px; background: var(--track); vertical-align: middle; overflow: hidden; }
.bar .fill { display: block; height: 100%; background: var(--pass); }
.bar-48 { width: 48px; }
.bar-120 { width: 120px; }

/* Sections */
.sec { margin-top: 48px; }
h2 { font-size: 20px; line-height: 28px; font-weight: 700; color: var(--ink-strong); letter-spacing: -0.01em; margin-bottom: 16px; }
.sec > h2 + p.caption { margin-top: -8px; margin-bottom: 16px; }
h3, h4 { font-size: 14px; line-height: 20px; font-weight: 700; color: var(--ink-strong); }
.table-wrap { overflow-x: auto; max-width: 100%; }

/* Header */
.page-head { padding-top: 32px; padding-bottom: 24px; }
h1 { font-size: 32px; line-height: 40px; font-weight: 700; color: var(--ink-strong); letter-spacing: -0.01em; }
h1::after { content: ""; display: block; width: 64px; height: 3px; background: var(--cyan); margin-top: 8px; }
.subline { margin-top: 12px; font-size: 14px; color: var(--muted); }
.toplinks { margin-top: 8px; font-size: 14px; }
.toplinks .sep { color: var(--muted); }

/* Status band */
.band { background: var(--band); padding-top: 24px; padding-bottom: 24px; }
.band-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 32px; align-items: start; }
.status { min-width: 0; }
.headline { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.figure { font-size: 32px; line-height: 40px; font-weight: 700; color: var(--ink-strong); letter-spacing: -0.01em; }
.fig-text { font-size: 14px; color: var(--ink); }
.split { margin-top: 4px; font-size: 14px; color: var(--muted); }
.outage-line { margin-top: 4px; font-size: 12px; color: var(--incon); }
.view-row { margin-top: 16px; display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
.vs-hint { flex-basis: 100%; font-size: 12px; color: var(--muted); }

/* View switch */
.view-switch { position: relative; display: inline-flex; align-items: center; gap: 8px; cursor: pointer; font-size: 14px; user-select: none; }
.vs-input {
  position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; border: 0;
  overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap;
}
.vs-track { position: relative; display: inline-block; flex: none; width: 44px; height: 24px; border-radius: 12px; background: var(--muted); }
.vs-knob { position: absolute; top: 3px; left: 3px; width: 18px; height: 18px; border-radius: 50%; background: #fff; box-shadow: 0 1px 2px rgba(11, 6, 77, .35); transition: left 120ms ease; }
.vs-input:checked + .vs-track { background: var(--brand); }
.vs-input:checked + .vs-track .vs-knob { left: 23px; }
.vs-text { color: var(--ink); font-weight: 400; }
.vs-summary { color: var(--ink-strong); font-weight: 700; }
.view-switch:has(.vs-input:checked) .vs-summary { color: var(--ink); font-weight: 400; }
.vs-input:checked ~ .vs-detail { color: var(--ink-strong); font-weight: 700; }
.view-switch:hover .vs-track { background: var(--ink); }
.view-switch:hover .vs-input:checked + .vs-track { background: var(--brand-hover); }
.view-switch:hover .vs-input:not(:checked) ~ .vs-detail { text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 3px; }
.view-switch:has(.vs-input:checked):hover .vs-summary { text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 3px; }
.vs-input:focus-visible + .vs-track { outline: 2px solid var(--brand); outline-offset: 2px; }
@media (prefers-reduced-motion: reduce) {
  .vs-knob { transition: none; }
}

/* Collection lines */
.coll-part, .coll-lines { min-width: 0; }
.cl-note { margin-top: 8px; font-size: 12px; color: var(--muted); }
.cl-dropped { margin-top: 8px; font-size: 14px; color: var(--muted); }
/* One grid for every line, so the lines align whatever their notes: name, bar, then the count,
   whose notes wrap under the count, never under the name. Below 1120px the right column is too
   narrow for three columns, and every line stacks the same way: name and bar, then the count. */
.coll-lines li { display: grid; grid-template-columns: 160px 132px minmax(0, 1fr); align-items: center; min-height: 24px; }
.cl-fig { min-width: 0; }
@media (max-width: 1119px) {
  .coll-lines li { grid-template-columns: 160px minmax(0, 1fr); row-gap: 4px; }
  .cl-fig { grid-column: 1 / -1; }
}
.coll-lines li + li { margin-top: 4px; }
.cl-name { flex: none; width: 160px; padding-right: 8px; font-size: 14px; font-weight: 700; }
.coll-lines .bar { flex: none; margin-right: 12px; }
.cl-stat { white-space: nowrap; }
.cl-left { margin-left: 8px; font-size: 14px; color: var(--muted); white-space: nowrap; display: inline-block; }

/* The devices the wallets ran on (detailed view) */
.devices-note { margin-top: 8px; }

/* Key */
.key-block { margin-bottom: 16px; }
ul.key { display: flex; flex-wrap: wrap; gap: 8px 24px; font-size: 12px; }
ul.key li { display: flex; align-items: center; gap: 8px; }
ul.key.key-changes { margin-top: 8px; }
.k-glyph { display: inline-flex; align-items: center; justify-content: center; width: 18px; flex: none; }
.reason-key { margin-top: 16px; }
.reason-key dl { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 48px; margin-top: 8px; font-size: 12px; }
.reason-key dt { color: var(--ink); font-weight: 700; }
.reason-key dd { margin: 0; }

/* Matrix */
.matrix-frame { position: relative; }
.matrix-frame::after {
  content: ""; display: none; position: absolute; top: 0; right: 0; bottom: 0; width: 24px; z-index: 4;
  background: linear-gradient(to right, rgba(255, 255, 255, 0), #fff); pointer-events: none;
}
.matrix-wrap:not(.fit-desktop) { overflow-x: auto; }
table.matrix { border-collapse: separate; border-spacing: 0; }
@media (min-width: 641px) {
  /* The row head 240px, Passed 80px, the wallet columns share the rest, in both views. */
  .matrix-wrap.fit-desktop table.matrix { width: 100%; table-layout: fixed; }
  .matrix-wrap.fit-desktop .matrix thead th.rt-head { width: 80px; }
  .matrix-wrap.fit-desktop .matrix thead th.wcol, .matrix-wrap.fit-desktop td.cell { min-width: 0; }
}

.matrix thead th {
  position: sticky; top: 0; z-index: 2; background: var(--bg);
  padding: 8px 12px; vertical-align: bottom; text-align: center; font-weight: 400;
  box-shadow: inset 0 -1px 0 var(--line-strong);
}
.matrix thead th.corner { width: 240px; min-width: 240px; max-width: 240px; text-align: left; }
.matrix thead th.wcol { min-width: 72px; }
.wlabel { display: flex; flex-direction: column; align-items: center; gap: 4px; }
.wname { font-size: 12px; line-height: 16px; font-weight: 700; color: var(--ink-strong); text-align: center; }
.variant { display: block; font-weight: 400; color: var(--muted); }
.wcol .ver { display: block; margin-top: 4px; color: var(--muted); font-weight: 400; }
.matrix thead th.rt-head { text-align: right; font-size: 12px; font-weight: 700; color: var(--ink-strong); }

/* Collection band rows */
.matrix tr.coll-band > th { background: var(--band); padding: 8px; text-align: left; font-weight: 400; vertical-align: middle; }
tbody.coll + tbody.coll tr.coll-band > th { border-top: 24px solid var(--bg); }
.band-label { position: sticky; left: 0; display: inline-block; }
.cb-name { font-size: 16px; line-height: 24px; font-weight: 700; color: var(--ink-strong); margin-right: 12px; }
.cb-stat { font-size: 14px; color: var(--muted); margin-right: 12px; }
.cb-stat .stat { color: var(--ink); }
.cb-note { display: inline-block; font-size: 14px; color: var(--muted); margin-right: 12px; white-space: nowrap; }
.cb-cap { font-size: 12px; color: var(--muted); }

/* Type band rows */
.matrix tr.type-band > th { background: none; border: 0; padding: 16px 8px 4px; text-align: left; font-weight: 400; vertical-align: bottom; }
.tb-name { font-size: 14px; font-weight: 700; color: var(--ink-strong); }
.tb-cap { margin-left: 12px; font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }

/* Agent rows */
.matrix tr.agent > * { border-bottom: 1px solid var(--line); }
.matrix th.row-head { width: 240px; min-width: 240px; max-width: 240px; padding: 8px 12px; text-align: left; font-size: 14px; font-weight: 400; color: var(--ink); vertical-align: middle; background: var(--bg); }
.matrix .label { display: flex; align-items: center; gap: 8px; }
.matrix .name { font-size: 14px; color: var(--ink); }
.role { font-size: 12px; color: var(--muted); }
.lines { flex: 0 1 auto; min-width: 0; }
.m-total { font-size: 12px; color: var(--muted); margin-top: 4px; }
.matrix tr.agent:hover > th, .matrix tr.agent:hover > td { background: #f7f7fa; }
td.cell { position: relative; min-width: 72px; padding: 8px 12px; text-align: center; vertical-align: middle; }
td.cell.s-pass { background: var(--pass-tint); }
.matrix tr.agent:hover > td.cell.s-pass { background: #d3ecdc; }
.g { display: block; margin: auto; }
.g-pass { width: 18px; height: 18px; }
.g-fail { width: 12px; height: 12px; }
.g-incon { width: 16px; height: 16px; }
.g-skip, .g-none { width: 18px; height: 18px; color: var(--muted); }
.g-uncounted { width: 14px; height: 14px; }
.g-blocked { width: 14px; height: 14px; }
.mark { position: relative; display: inline-block; }
.mark .g { display: block; }
.chg { font-size: 10px; line-height: 1; }
.chg-fixed { color: var(--pass); }
.chg-broke { color: var(--fail); }
.mark .chg { position: absolute; top: -4px; right: -10px; font-size: 10px; line-height: 1; }
.reason {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; overflow: hidden;
  font-size: 12px; line-height: 16px; color: var(--muted); text-align: center; margin-top: 4px;
}
td.rt { text-align: right; vertical-align: middle; font-size: 14px; padding: 8px 12px; white-space: nowrap; }
td.rt .bar { display: block; margin-left: auto; margin-top: 4px; }

/* Flow line */
.flow-row { display: flex; align-items: flex-start; gap: 24px; margin-top: 24px; }
.flow-suite { flex: none; width: 96px; font-size: 14px; font-weight: 700; color: var(--ink-strong); }
.stages { display: flex; flex: 1; min-width: 0; overflow-x: auto; padding-bottom: 4px; }
.stage { position: relative; flex: 1 0 96px; min-width: 96px; padding: 0 12px 0 0; }
.stage::before { content: ""; position: absolute; top: 4px; left: 0; right: 0; height: 1px; background: var(--line-strong); }
.dot { position: relative; display: block; width: 10px; height: 10px; border-radius: 50%; background: var(--line-strong); margin-bottom: 8px; }
.stage.done .dot { background: var(--pass); }
.s-label { display: block; font-size: 12px; line-height: 16px; }
.s-count { display: block; margin-top: 4px; }
.s-count .n { font-size: 14px; font-weight: 700; color: var(--ink-strong); }
.stage.done .s-count .n { color: var(--pass); }
.s-count .n.none { color: var(--muted); font-weight: 400; }
.unit { font-size: 12px; color: var(--muted); margin-left: 4px; }
.s-reasons { display: block; }
.s-reason { display: block; font-size: 12px; line-height: 16px; color: var(--muted); }
.flowline > p.caption { max-width: 680px; }
p.off-line { margin-top: 8px; font-size: 12px; color: var(--muted); }

/* History */
.hist-part + .hist-part { margin-top: 32px; }
.hist-part > h3 { margin-bottom: 8px; }
.lead-s { max-width: 680px; font-size: 14px; }
.moves { display: flex; gap: 48px; margin-top: 24px; align-items: flex-start; }
.move-list { min-width: 0; }
.move-list h4 { font-size: 14px; line-height: 20px; font-weight: 700; color: var(--ink-strong); margin: 0 0 8px; }
.mini-label { font-size: 12px; color: var(--muted); margin-top: 8px; }
.move-list ul { font-size: 14px; }
.move-list li { margin-top: 4px; }
.move-list li:first-child { margin-top: 0; }
.hist-part > p.caption { margin-top: 8px; }
.runs { margin-top: 12px; }
.run { display: flex; align-items: center; padding: 4px 0; }
.when { flex: none; width: 200px; font-size: 14px; white-space: nowrap; }
.now { font-size: 12px; color: var(--muted); margin-left: 8px; }
.run.current .when { font-weight: 700; }
.run-bar { display: flex; align-items: center; min-width: 0; flex: 1; }
.run-bar .bar { flex: none; width: calc(min(480px, 100% - 160px) * var(--f, 1)); }
.run-bar .stat { margin-left: 8px; white-space: nowrap; }
.run-bar .nil, .hist td.coll.nil { font-size: 12px; color: var(--muted); }
table.hist { font-size: 14px; }
.hist th, .hist td { padding: 8px 12px; border-bottom: 1px solid var(--line); vertical-align: middle; }
.hist thead th { font-size: 12px; font-weight: 700; color: var(--ink-strong); border-bottom: 1px solid var(--line-strong); }
.hist th.when { width: auto; padding-left: 0; white-space: nowrap; font-weight: 400; }
.hist th.coll-head { display: table-cell; }
.hist td.coll { white-space: nowrap; }
.hist td.coll .bar { display: block; margin-top: 4px; }
.hist td.coll.none { text-align: center; color: var(--muted); }
.hist tr:hover > * { background: #f7f7fa; }

/* History: count bars */
.trend { margin: 0 0 24px; --barw: 16px; }
.trend > p.caption { margin-bottom: 12px; max-width: 680px; }
.tr-none { margin-top: 0; }
.tr-panel + .tr-panel { margin-top: 24px; }
.tr-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px;
           font-size: 14px; line-height: 20px; margin-bottom: 4px; }
.tr-name { font-weight: 700; color: var(--ink-strong); }
.tr-note { font-size: 12px; color: var(--muted); }
.tr-clause { white-space: nowrap; }
.tr-key { font-size: 12px; color: var(--muted); margin-left: auto; white-space: nowrap; }
.tr-key .k-pass { color: var(--pass); }
.tr-key .k-fail { color: var(--fail); }
.tr-key .k-none { color: var(--none); }
.tr-row { display: grid; grid-template-columns: 40px minmax(0, 1fr); padding-right: 12px; margin-top: 12px; }
.tr-xaxis { margin-top: 0; }
.tr-y { position: relative; }
.tr-y span { position: absolute; right: 8px; font-size: 12px; line-height: 12px; color: var(--muted); }
.tr-plot { display: block; width: 100%; overflow: visible; }
.tr-plot .grid line { stroke: var(--line); stroke-width: 1; }
.tr-plot .grid line.base { stroke: var(--line-strong); }
.tr-plot .hit { fill: transparent; }
.tr-plot .seg { stroke-width: var(--barw); stroke-linecap: butt; }
.tr-plot .seg-pass { stroke: var(--pass); }
.tr-plot .seg-fail { stroke: var(--fail); }
.tr-plot .seg-none { stroke: var(--none); }
.tr-plot text { font-size: 12px; fill: var(--ink); }
.tr-plot text.bl-now { font-weight: 700; fill: var(--ink-strong); }
.tr-plot text.bl-d, .tr-plot text.bl-x, .tr-plot text.bl-none { display: none; }
.tr-plot text.bl-out, .tr-plot text.bl-w { fill: var(--incon); }
.tr-plot .week line { stroke: var(--muted); stroke-width: 1; }
.tr-plot .week text { fill: var(--muted); }
.tr-plot .gl { pointer-events: all; }
@media (min-width: 641px) { .tr-plot text.bl-d { display: inline; } }
@media (min-width: 1120px) { .tr-plot text.bl-x { display: inline; } }
.tr-x { position: relative; height: 36px; }
.tr-x .dl, .tr-x .bk { position: absolute; top: 4px; transform: translateX(-50%);
                       font-size: 12px; line-height: 16px; color: var(--muted); text-align: center; white-space: nowrap; }
.tr-x .dl span { display: block; min-height: 16px; }
.tr-x .d1 { color: var(--ink); }
.tr-x .bk-m { display: none; }
.tr-x .dl .d2-p { display: none; }
.tr-plot text.bl-end { text-anchor: end; }
.tr-row.tr-notes { margin-top: 0; }
.tr-notes svg { display: block; width: 100%; overflow: visible; }
.tr-notes .nl { stroke: var(--note); stroke-width: 2; }
.tr-notes .nt { stroke: var(--note); stroke-width: 1.5; }
.tr-notes .nh { stroke: transparent; stroke-width: 12; pointer-events: stroke; }
.tr-notes text { font-size: 11px; font-weight: 700; fill: var(--note); }
.tool-intro { font-size: 14px; max-width: 680px; margin-top: 8px; }
table.tool-log { width: 100%; table-layout: fixed; border-collapse: collapse; margin-top: 12px; }
.tool-log thead th { padding: 4px 8px; font-size: 12px; font-weight: 700; color: var(--muted); text-align: left; border-bottom: 1px solid var(--line); }
.tool-log td { padding: 8px; vertical-align: top; border-bottom: 1px solid var(--line); font-size: 14px; color: var(--ink); overflow-wrap: anywhere; }
.tool-log .tl-n { width: 32px; }
.tool-log td.tl-n { font-size: 12px; font-weight: 700; color: var(--note); }
.tool-log .tl-date { width: 120px; white-space: nowrap; }
.tool-log .tl-who { width: 208px; }
.tool-log .tl-name { font-weight: 700; color: var(--ink-strong); }
.tool-log .tl-ver { font-size: 13px; }
.tool-log .tl-sub { display: block; font-size: 12px; color: var(--muted); }
.tool-log .tl-all { color: var(--muted); }
.rh td.nil, .rh .rh-sub, .rh .rh-builds, .rh .rh-why { font-size: 12px; color: var(--muted); }
.rh .rh-sub { display: block; }
.rh .rh-tool { display: block; font-size: 12px; color: var(--note); }
.rh td.rh-drop { font-size: 12px; color: var(--muted); }
.rh .rh-drop-l { display: block; overflow-wrap: anywhere; }
.rh .rh-out { display: block; font-size: 12px; color: var(--incon); }
.rh td.nil .rh-out { display: inline; }
.rh td.none { color: var(--muted); }
.rh td { vertical-align: top; }
.rh tr.current > th, .rh tr.current .frac { font-weight: 700; }
.rh th.when .now { font-weight: 400; }
@media (max-width: 899px) {
  /* Run history, compact: each run is a card, so seven columns never scroll sideways. */
  .rh, .rh tbody, .rh tr, .rh th, .rh td { display: block; }
  .rh thead { display: none; }
  .rh tr { padding: 8px 0; border-bottom: 1px solid var(--line); }
  .rh th, .rh td { border: 0; padding: 2px 0; }
  .rh td::before { content: attr(data-label) ": "; font-size: 12px; color: var(--muted); }
  .rh td.rh-drop::before { content: none; }
  .rh td.none, .rh td.rh-why:empty, .rh td.rh-builds:empty, .rh td.rh-drop:empty { display: none; }
  .rh .rh-sub { display: inline; margin-left: 8px; }
  .rh tr:hover > * { background: none; }
}

/* About */
.info { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 24px 48px; }
.info-col { min-width: 0; }
.info-block + .info-block { margin-top: 24px; }
.info-block h3 { margin-bottom: 4px; }
.info-block p { font-size: 14px; max-width: 680px; }
.info-block p + p { margin-top: 8px; }
.repo-links { display: flex; flex-wrap: wrap; gap: 8px 16px; margin-top: 12px; }

/* Footer */
.page-foot { margin-top: 48px; padding-bottom: 32px; font-size: 12px; color: var(--muted); }
.page-foot::before { content: ""; display: block; height: 1px; background: var(--line); margin-bottom: 24px; }

@media (max-width: 640px) {
  .wrap { padding-left: 16px; padding-right: 16px; }
  .d-only { display: none !important; }
  .m-only { display: inline; }
  .m-total { display: block; }
  h1 { font-size: 24px; line-height: 32px; }
  .band-grid { grid-template-columns: minmax(0, 1fr); gap: 16px; }
  .figure { font-size: 24px; line-height: 32px; }
  .cl-name { width: 120px; }
  .coll-lines li { grid-template-columns: 120px minmax(0, 1fr); }
  .coll-lines .bar { width: 100px; }

  .matrix .label { align-items: flex-start; }

  /* The changelog: one block per entry. */
  .tool-log thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  .tool-log, .tool-log tbody, .tool-log tr, .tool-log td { display: block; }
  .tool-log tr { padding: 8px 0; border-bottom: 1px solid var(--line); }
  .tool-log td { padding: 0; border-bottom: 0; width: auto; }
  .tool-log td.tl-n, .tool-log td.tl-date { display: inline; font-size: 12px; color: var(--muted); }
  .tool-log td.tl-n { color: var(--note); font-weight: 700; margin-right: 8px; }
  .tool-log td.tl-n:empty { margin-right: 0; }
  .tool-log td.tl-note { margin-top: 4px; }

  .reason-key dl { grid-template-columns: 1fr; }
  /* The chart: thinner bars, "+4" instead of "+4 runs", only this run's bar labelled. */
  .trend { --barw: 10px; }
  .tr-plot.thin .seg { stroke-width: 8px; }
  .tr-plot text.bl-d, .tr-plot text.bl-x { display: none !important; }
  .tr-plot text.bl-endm { text-anchor: end; }
  .tr-x .x-skip { display: none; }
  .tr-x .dl .d2-d { display: none; }
  .tr-x .dl .d2-p { display: block; }
  .tr-x .bk-d { display: none; }
  .tr-x .bk-m { display: inline; }
  .info { grid-template-columns: minmax(0, 1fr); }
  .moves { flex-direction: column; gap: 24px; }
  .run { flex-wrap: wrap; }
  .when { flex: 0 0 100%; width: auto; }
  .run-bar { flex: 1 1 100%; }
  .run-bar .bar { width: calc(min(480px, 100% - 140px) * var(--f, 1)); }
  .flow-row { flex-direction: column; gap: 8px; }
  .flow-suite { width: auto; }
  .stages { width: 100%; flex-wrap: wrap; overflow-x: visible; row-gap: 16px; }

  /* Matrix, shared by both modes: vertical wallet labels, 128px row head */
  .matrix thead th { padding: 8px 0; }
  .matrix thead th.corner, .matrix th.row-head { width: 128px; min-width: 128px; max-width: 128px; }
  .matrix th.row-head { padding: 8px 4px 8px 0; }
  .matrix .name { overflow-wrap: break-word; }
  .wlabel { gap: 4px; height: 104px; justify-content: space-between; }
  .wcol .ver-code { display: none; }
  /* The total column moves under the row name. It keeps a zero-width slot so the band rows'
     colspan still matches the table's columns. */
  .matrix th.rt-head, .matrix td.rt { width: 0; min-width: 0; padding: 0; }
  .matrix th.rt-head > *, .matrix td.rt > * { display: none; }
  .wname { display: inline-block; writing-mode: vertical-rl; transform: rotate(180deg); white-space: nowrap; font-size: 12px; font-weight: 700; }
  .variant { display: inline; }
  .wcol .ver { max-width: 64px; margin-left: auto; margin-right: auto; overflow-wrap: anywhere; }
  .band-label { max-width: calc(100vw - 48px); }

  /* Matrix, scroll mode (the default at this width; fit mode overrides below) */
  .matrix-wrap { overflow-x: auto; }
  .matrix th.row-head { position: sticky; left: 0; z-index: 1; background: var(--bg); }
  .matrix tr.agent:hover > th.row-head { background: #f7f7fa; }
  .matrix thead th.corner { left: 0; z-index: 3; }
  .matrix thead th.wcol { min-width: 64px; }
  td.cell { min-width: 64px; padding: 8px 4px; }
  .matrix td.cell:last-child, .matrix td.cell:has(+ td.rt) { padding-right: 24px; }
  .matrix thead th.wcol:last-child, .matrix thead th.wcol:has(+ th.rt-head) { padding-right: 24px; }
  .matrix-frame:has(.matrix-wrap:not(.fit-mobile))::after { display: block; }
  body:has(#view-detail:checked) .matrix-frame::after { display: block; }

  /* Matrix, fit mode: fit-mobile wrapper in the summary view. Nothing scrolls sideways. */
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile { overflow: visible; }
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix { width: 100%; table-layout: fixed; }
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix thead th.wcol { min-width: 0; padding: 8px 0; }
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix td.cell { min-width: 0; padding: 4px 0; }
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix thead th.wcol:last-child,
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix thead th.wcol:has(+ th.rt-head) { padding-right: 0; }
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix td.cell:last-child,
  body:not(:has(#view-detail:checked)) .matrix-wrap.fit-mobile .matrix td.cell:has(+ td.rt) { padding-right: 0; }
}
"""

PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{title}</title>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>{css}</style>
</head>
<body>
  {header}
  {status}
  <main class="wrap">
    {results}
    {flowline}
    {history}
    {about}
  </main>
  <footer class="wrap page-foot">Generated {generated}</footer>
  <script>{script}</script>
</body>
</html>
"""

# The only script on the page: makes the detailed view linkable as #detailed. Without it the
# CSS toggle works exactly the same; only the link does not.
SCRIPT = """
try {
  var box = document.getElementById("view-detail");
  if (location.hash === "#detailed") box.checked = true;
  box.addEventListener("change", function () {
    history.replaceState(null, "", box.checked ? "#detailed" : location.pathname + location.search);
  });
} catch (e) {}
"""

OTHER = "Other"
OTHER_CAPTION = "Services not yet assigned to a collection."
ROLE_FLOWS = (("issuance", "Issuers", "issuer"), ("verification", "Verifiers", "verifier"))
ROLE_WORD = {flow: word for flow, _, word in ROLE_FLOWS}
NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                "ten")


def _number_word(n: int) -> str:
    return NUMBER_WORDS[n] if 0 <= n < len(NUMBER_WORDS) else str(n)


def _pct(part: int, whole: int) -> int:
    """A percentage rounded half-up to an integer (round() would round half to even)."""
    return (200 * part + whole) // (2 * whole) if whole else 0


def _share(part: int, whole: int) -> str:
    """A CSS width for part/whole, as a percentage with two decimals."""
    return f"{100 * part / whole:.2f}%" if whole else "0%"


def _bar(part: int, whole: int, cls: str = "") -> str:
    """The page's one bar: a track with the passed share filled. Always sits by its label."""
    extra = f" {cls}" if cls else ""
    return (f'<span class="bar{extra}" aria-hidden="true">'
            f'<span class="fill" style="width:{_share(part, whole)}"></span></span>')


def stat(passed: int, total: int, pct: bool = True) -> str:
    """The page's one number format: "31% 54/176", or the bare fraction "8/10".

    The percentage comes first and is left out when ``pct`` is false (small denominators, where
    a percentage is false precision) or when there is nothing to divide by.
    """
    frac = f'<span class="frac">{passed}/{total}</span>'
    if pct and total:
        return f'<span class="stat"><span class="pct">{_pct(passed, total)}%</span> {frac}</span>'
    return f'<span class="stat">{frac}</span>'


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _day(run_ts: str) -> str:
    """A run directory name as a date without the time: "24 Sep 2026"."""
    try:
        dt = datetime.strptime(run_ts, "%Y-%m-%d_%H-%M-%S")
    except (ValueError, TypeError):
        return str(run_ts)
    return f"{dt.day} {dt:%b %Y}"


def _run_date(run_ts: str) -> str:
    """Render a run directory name as a readable date, or pass it through."""
    try:
        dt = datetime.strptime(run_ts, "%Y-%m-%d_%H-%M-%S")
    except (ValueError, TypeError):
        return str(run_ts)
    return f"{dt.day} {dt:%b %Y, %H:%M}"


def load_agent_types(registry: Path = REPO_ROOT / "config" / "providers.json") -> dict:
    """Map each matrix row to the credential type its registry entry declares.

    Returns {row: {"name", "format", "vct" or "doctype"}} for the entries that carry a
    `credential_type`; rows without one are absent. Like the groups, the type is declared next to
    the provider in config/providers.json, so it cannot drift from a list kept here.
    """
    try:
        data = json.loads(registry.read_text())
    except (OSError, ValueError):
        return {}
    types = {}
    for section, suffix in (("issuers", "issuer"), ("verifiers", "verifier")):
        for name, entry in (data.get(section) or {}).items():
            ctype = entry.get("credential_type") if isinstance(entry, dict) else None
            if isinstance(ctype, dict) and ctype.get("name"):
                types[f"{name}_{suffix}"] = {k: ctype[k] for k in ("name", "format", "vct",
                                                                    "doctype") if ctype.get(k)}
    return types


# ---------------------------------------------------------------------------
# What is shown: the hiding rule, applied once
# ---------------------------------------------------------------------------
# Hiding is decided over the whole run, never per collection. A row (issuer or verifier) with no
# pass with any wallet is not shown, and a wallet column with no pass in any test of the run is
# not shown. A wallet that passed anywhere keeps its column in every collection, where its other
# cells are ordinary cells. A block or collection left with no rows is dropped. Every renderer
# reads visible_layout(), so no part of the page can show (or name) something the matrix leaves
# out. Hiding is display-only: data.json and the history keep every cell.


def _row_cells(matrix: dict, flow: str, agent: str) -> dict:
    """{column key: cell} for one row."""
    return {col: agents[agent] for col, agents in (matrix.get(flow) or {}).items()
            if agent in agents}


def _counted(cell: Optional[dict]) -> bool:
    """Whether a cell counts in the page's totals: a pass, fail or error that the wallet, not the
    test framework, decided (counted())."""
    return (bool(cell) and cell.get("outcome") in COUNTED_OUTCOMES
            and counted(cell["outcome"], cell.get("reason")))


def _uncounted(cell: Optional[dict]) -> bool:
    """A failure of the test framework itself: shown and labelled, left out of every total."""
    return bool(cell) and cell.get("outcome") in COUNTED_OUTCOMES and not _counted(cell)


def _passed(cell: Optional[dict]) -> bool:
    return bool(cell) and cell.get("outcome") == "Passed"


# ---------------------------------------------------------------------------
# What every figure counts: one predicate, for the current run and for each recorded run
# ---------------------------------------------------------------------------
# User rule 2026-11-26 (after iter-4.1): a wallet, issuer or verifier left out of the matrix is
# removed from the report, so every figure describes exactly what the matrix draws. A cell
# counts only if it is drawn (its wallet passed something in that run, and its issuer or
# verifier passed with some wallet in that run) and counted (pass, fail or error, not stopped
# by the testing side). A recorded run is judged under its own hiding, from its own cells.


def type_keys(groups: dict, types: dict):
    """A function agent -> (type key, typed): the registry's credential type name, or for an agent
    without one its collection ("Other" when it has none). Blocked compares issuance and
    verification by this key."""
    def of(agent: str) -> tuple:
        ctype = types.get(agent)
        if ctype and ctype.get("name"):
            return ctype["name"], True
        return groups.get(agent, OTHER), False
    return of


def matrix_type_keys(matrix: dict):
    return type_keys(matrix.get("agent_groups") or {}, matrix.get("agent_types") or {})


class ReportRun:
    """One run's cells as {(flow, column, agent): (outcome, reason)}, with the wallet columns
    and the (flow, agent) rows that passed at least once: the run's drawn set, and the cells that
    are Blocked or Not delivered: {(flow, column, agent): (type key, typed)}, the kind of each in
    `kind` ("blocked" / "undelivered").

    A cell is Not delivered when it failed with category unroutable, in any role.

    A cell is Blocked when it is a verification that failed with no_match or nothing_to_present
    and no issuance of its credential type (type_of) passed in the same wallet column. Without
    type_of every agent shares one type."""

    def __init__(self, cells, type_of=None):
        self.cells = {}
        for flow, col, agent, outcome, reason in cells:
            self.cells[(flow, col, agent)] = (outcome, reason)
        self.columns = {col for (_, col, _), (o, _) in self.cells.items() if o == "Passed"}
        self.rows = {(flow, agent) for (flow, _, agent), (o, _) in self.cells.items()
                     if o == "Passed"}
        type_of = type_of or (lambda agent: ("", False))
        issued = {(col, type_of(agent)[0]) for (flow, col, agent), (o, _) in self.cells.items()
                  if flow == "issuance" and o == "Passed"}
        self.blocked = {}
        self.kind = {}
        for (flow, col, agent), (outcome, reason) in self.cells.items():
            if outcome == "Failed" and reason == "unroutable":
                self.blocked[(flow, col, agent)] = type_of(agent)
                self.kind[(flow, col, agent)] = "undelivered"
            elif flow == "verification" and outcome == "Failed" and reason in MATCH_REASONS:
                ctype = type_of(agent)
                if (col, ctype[0]) not in issued:
                    self.blocked[(flow, col, agent)] = ctype
                    self.kind[(flow, col, agent)] = "blocked"

    @classmethod
    def of_matrix(cls, matrix: dict) -> "ReportRun":
        return cls(((flow, col, agent, (cell or {}).get("outcome"), (cell or {}).get("reason"))
                    for flow, col, agent, cell in _all_cells(matrix)),
                   matrix_type_keys(matrix))

    @classmethod
    def of_entry(cls, entry: dict, type_of=None) -> "ReportRun":
        """A recorded run, from its stored "Outcome:reason" tokens (old "harness" read as
        setup)."""
        def tokens():
            for flow, section in (entry.get("cells") or {}).items():
                for col, agents in (section or {}).items():
                    for agent, token in agents.items():
                        outcome, _, reason = str(token).partition(":")
                        yield flow, col, agent, outcome, canonical_category(reason or None)
        return cls(tokens(), type_of)

    def state(self, flow: str, col: str, agent: str) -> str:
        """The display state of one cell of the run (see display_state)."""
        outcome, reason = self.cells.get((flow, col, agent), (None, None))
        return display_state({"outcome": outcome, "reason": reason},
                             self.kind.get((flow, col, agent), False))


def drawn(run: ReportRun, flow: str, agent: str, column: str) -> bool:
    """Whether the run's matrix draws this cell: its wallet and its row each passed something."""
    return column in run.columns and (flow, agent) in run.rows


def in_report(run: ReportRun, flow: str, agent: str, column: str) -> bool:
    """Whether the cell counts in the report's figures: drawn, and a pass, fail or error that
    the testing side did not stop (and, with BLOCKED_COUNTS off, not Blocked). Every figure goes
    through this."""
    outcome, reason = run.cells.get((flow, column, agent), (None, None))
    return (drawn(run, flow, agent, column) and outcome in COUNTED_OUTCOMES
            and counted(outcome, reason)
            and (BLOCKED_COUNTS or (flow, column, agent) not in run.blocked))


def _type_blocks(rows: list, types: dict, registry_order: dict) -> list:
    """Split a typed collection's rows by credential type.

    Types with both an issuer and a verifier come first, then issuer-only, then verifier-only,
    alphabetical within each. The order is taken from every row in the run, before hiding, so a
    block does not move when one of its rows is hidden. Within a type, issuers come before
    verifiers, each in registry order. A row without a type falls into a plain role block after
    the typed ones.
    """
    by_type, untyped = {}, {flow: [] for flow, _, _ in ROLE_FLOWS}
    for flow, agent in rows:
        ctype = types.get(agent)
        if ctype:
            by_type.setdefault(ctype["name"], []).append((flow, agent))
        else:
            untyped[flow].append((flow, agent))

    def rank(name):
        flows = {flow for flow, _ in by_type[name]}
        side = 0 if len(flows) == 2 else (1 if "issuance" in flows else 2)
        return side, name.lower()

    last = len(registry_order)
    blocks = []
    for name in sorted(by_type, key=rank):
        members = sorted(by_type[name], key=lambda r: (r[0] != "issuance",
                                                       registry_order.get(r[1], last), r[1]))
        blocks.append({"title": name, "typed": True, "rows": members})
    for flow, title, _ in ROLE_FLOWS:
        if untyped[flow]:
            blocks.append({"title": title, "typed": False, "rows": untyped[flow]})
    return blocks


def _type_caption(rows: list, types: dict) -> str:
    """"dc+sd-jwt · eu.europa.ec.eudi.pid.1", or each distinct pair joined by " / "."""
    pairs = []
    for _, agent in rows:
        ctype = types.get(agent)
        if not ctype:
            continue
        pair = " · ".join(p for p in (ctype.get("format"), ctype.get("vct") or ctype.get("doctype"))
                          if p)
        if pair and pair not in pairs:
            pairs.append(pair)
    return " / ".join(pairs)


def shown_wallets(matrix: dict) -> list:
    """The wallet columns the matrix shows: those with at least one pass in the run, in run
    order. One set for the whole page; a column is never hidden in one collection only."""
    passed = {col for flow, col, _, cell in _all_cells(matrix) if _passed(cell)}
    return [w for w in matrix.get("wallets") or [] if w in passed]


def visible_layout(matrix: dict) -> list:
    """The collections of the run, each with what its part of the matrix shows.

    Returns one dict per collection that has rows in the run, in registry order with "Other"
    last:
      name, slug   the collection and its anchor ("c-" + slug)
      columns      the wallet column keys shown (the same for every collection: shown_wallets)
      blocks       [{"title", "typed", "caption", "rows": [(flow, agent), ...]}], shown rows only
      typed        whether the collection is split by credential type (else by role)
      passed/total over the cells the report counts (in_report): what the matrix draws
      uncounted    drawn cells stopped by the testing side
    A collection whose rows are all hidden comes back with no blocks and 0/0; the matrix skips
    it.
    """
    groups = matrix.get("agent_groups") or {}
    types = matrix.get("agent_types") or {}
    registry_order = {agent: i for i, agent in enumerate(groups)}
    columns = shown_wallets(matrix)
    run = ReportRun.of_matrix(matrix)

    rows_by_coll = {}
    for flow, _, _ in ROLE_FLOWS:
        for agent in matrix.get(f"{flow}_agents") or []:
            rows_by_coll.setdefault(groups.get(agent, OTHER), []).append((flow, agent))

    out = []
    for name in list(dict.fromkeys(groups.values())) + [OTHER]:
        rows = rows_by_coll.get(name)
        if not rows:
            continue
        cells = {row: _row_cells(matrix, *row) for row in rows}
        shown_rows = {row for row in rows if any(_passed(c) for c in cells[row].values())}
        typed = any(agent in types for _, agent in rows)
        if typed:
            blocks = _type_blocks(rows, types, registry_order)
        else:
            blocks = [{"title": title, "typed": False, "rows": [r for r in rows if r[0] == flow]}
                      for flow, title, _ in ROLE_FLOWS]
        visible = []
        for block in blocks:
            kept = [row for row in block["rows"] if row in shown_rows]
            if kept:
                caption = _type_caption(kept, types) if block["typed"] else ""
                visible.append({**block, "rows": kept, "caption": caption})
        counted_cells = [cells[(flow, agent)][col] for flow, agent in rows
                         for col in cells[(flow, agent)] if in_report(run, flow, agent, col)]
        drawn_cells = ([cells[row].get(col) for row in shown_rows for col in columns]
                       if visible else [])
        out.append({
            "name": name,
            "slug": slugify(name),
            "columns": columns if visible else [],
            "blocks": visible,
            "typed": typed,
            "passed": sum(_passed(c) for c in counted_cells),
            "total": len(counted_cells),
            "uncounted": sum(_uncounted(c) for c in drawn_cells),
        })
    return out


def shown_cells(layout: list) -> set:
    """Every (flow, column, agent) shown in the tables."""
    return {(flow, col, agent)
            for coll in layout for block in coll["blocks"] for flow, agent in block["rows"]
            for col in coll["columns"]}


def union_columns(matrix: dict, layout: list) -> list:
    """The matrix's wallet columns: shown_wallets(), when any collection has rows to show."""
    return shown_wallets(matrix) if any(coll["blocks"] for coll in layout) else []


def _all_cells(matrix: dict):
    """(flow, column, agent, cell) for every cell of the run."""
    for flow, _, _ in ROLE_FLOWS:
        for col, agents in (matrix.get(flow) or {}).items():
            for agent, cell in agents.items():
                yield flow, col, agent, cell


def state_counts(matrix: dict, only: Optional[set] = None) -> dict:
    """{"pass": n, "fail": n, "incon": n} over the cells the report counts (or only the given
    ones among them). Blocked cells are left to blocked_counts()."""
    counts = {"pass": 0, "fail": 0, "incon": 0}
    run = ReportRun.of_matrix(matrix)
    for flow, col, agent, cell in _all_cells(matrix):
        if not in_report(run, flow, agent, col) or (only is not None
                                                     and (flow, col, agent) not in only):
            continue
        state = run.state(flow, col, agent)
        if state in counts:
            counts[state] += 1
    return counts


def blocked_counts(matrix: dict) -> tuple:
    """(drawn, counted) Blocked and Not delivered cells together: the ones the matrix draws, and
    the ones among them the figures count (all of them with BLOCKED_COUNTS on, none with it off)."""
    run = ReportRun.of_matrix(matrix)
    keys = [(flow, col, agent) for flow, col, agent in run.blocked if drawn(run, flow, agent, col)]
    return len(keys), sum(in_report(run, flow, agent, col) for flow, col, agent in keys)


def kind_counts(matrix: dict) -> dict:
    """{"blocked": n, "undelivered": n}: the drawn cells of each kind."""
    run = ReportRun.of_matrix(matrix)
    out = {"blocked": 0, "undelivered": 0}
    for key, kind in run.kind.items():
        if drawn(run, key[0], key[2], key[1]):
            out[kind] += 1
    return out


# ---------------------------------------------------------------------------
# Header and overall status
# ---------------------------------------------------------------------------

# The link line under the title, to the reference blocks at the foot of the page. A label is shown
# only when its target is on the page: the last two are authored blocks (report_info.json).
TOP_LINKS = (("about-tests", "About these tests"), ("left-out", "What is left out"),
             ("reading-the-matrix", "Reading the matrix"),
             ("questions-or-issues", "Questions or issues"))

# The view switch. A checkbox, so it works with no script; role="switch" makes a screen reader
# announce "Detailed view, switch, on/off". The stylesheet reads its state with :has().
VIEW_SWITCH = (
    '<div class="view-row"><label class="view-switch" for="view-detail">'
    '<span class="vs-text vs-summary">Summary</span>'
    '<input type="checkbox" role="switch" id="view-detail" class="vs-input" '
    'aria-label="Detailed view" />'
    '<span class="vs-track" aria-hidden="true"><span class="vs-knob"></span></span>'
    '<span class="vs-text vs-detail">Detailed</span></label>'
    '<span class="vs-hint">Detailed adds why and where each test case did not pass, what changed '
    'since the last run, the full run history with its table, and each wallet\'s build and '
    'device.</span></div>'
)


def run_error_share(run: ReportRun) -> tuple:
    """(errors, test cases) over the cells a run counted before any hiding: pass, fail or error
    that the testing side did not stop. The outage test reads this."""
    outcomes = [o for o, r in run.cells.values() if o in COUNTED_OUTCOMES and counted(o, r)]
    return sum(o == "Error" for o in outcomes), len(outcomes)


def is_outage(errors: int, ran: int) -> bool:
    """A night when most test cases ended in an error: it points to the test environment."""
    return ran > 0 and 2 * errors > ran


def render_header(matrix: dict, targets: set) -> str:
    links = [f'<a href="#{slug}">{html.escape(label)}</a>' for slug, label in TOP_LINKS
             if slug in targets]
    line = ('<p class="toplinks">' + '<span class="sep"> · </span>'.join(links) + '</p>'
            if links else "")
    return (
        '<header class="page-head"><div class="wrap"><h1>Wallet interoperability</h1>'
        '<p class="subline">Findy Wallet Tester · test run '
        f'{html.escape(_run_date(matrix["run_ts"]))}</p>{line}</div></header>'
    )


FRAMEWORK_TIP = (
    "Something on the testing side stopped these tests, not the wallet: missing configuration, "
    "a device PIN prompt, a lost device session. They are shown in the matrix but count in no "
    "figure."
)


OVERVIEW_NOTE = ("Every figure counts only the test cases shown in the matrix. Wallets, issuers "
                 "and verifiers that passed nothing in this run are left out and not counted, "
                 "and so is a test stopped by the testing side.")


def render_status(matrix: dict, layout: list, dropped: str = "") -> str:
    """The overall figure, the run's failed/inconclusive split, the switch, and one line per
    collection. Whole-run counts: hidden cells included, as every total on the page."""
    counts = state_counts(matrix)
    passed, failed, incon = counts["pass"], counts["fail"], counts["incon"]
    blocked, blocked_in = blocked_counts(matrix)
    total = passed + failed + incon + blocked_in
    run = ReportRun.of_matrix(matrix)
    # Only drawn cells: a testing-side stop in a left-out row or column is mentioned nowhere.
    uncounted = sum(_uncounted(cell) for flow, col, agent, cell in _all_cells(matrix)
                    if drawn(run, flow, agent, col))
    extra = (f'<span class="sep"> · </span><span class="uncounted" '
             f'title="{html.escape(FRAMEWORK_TIP, quote=True)}">{uncounted} not counted</span>'
             if uncounted else "")
    kinds = kind_counts(matrix)
    blocked_part = (f'<span class="sep"> · </span><span class="blocked-n" '
                    f'title="{html.escape(BLOCKED_META["description"], quote=True)}">'
                    f'{kinds["blocked"]} blocked</span>' if kinds["blocked"] else "")
    blocked_part += (f'<span class="sep"> · </span><span class="blocked-n" '
                     f'title="{html.escape(FAILURE_CATEGORIES["unroutable"]["description"], quote=True)}">'
                     f'{kinds["undelivered"]} not delivered</span>' if kinds["undelivered"] else "")
    errors, ran = run_error_share(run)
    outage = (f'<p class="outage-line">Most test cases in this run ended in an error '
              f'({errors} of {ran}), which points to a test-environment outage rather than '
              f'the wallets.</p>' if is_outage(errors, ran) else "")
    # The overview alone reads count first (user rule 2026-11-26): "54 of 175 ... (31%)".
    pct = f" ({_pct(passed, total)}%)" if total else ""
    lines = []
    for coll in layout:
        name = html.escape(coll["name"])
        if coll["blocks"]:
            name = f'<a href="#c-{coll["slug"]}">{name}</a>'
        notes = ""
        if coll["uncounted"]:
            notes += (f'<span class="cl-left" title="{html.escape(FRAMEWORK_TIP, quote=True)}">'
                      f'· {coll["uncounted"]} not counted</span>')
        cpct = f' ({_pct(coll["passed"], coll["total"])}%)' if coll["total"] else ""
        lines.append(f'<li><span class="cl-name">{name}</span>'
                     f'{_bar(coll["passed"], coll["total"], "bar-120")}'
                     f'<span class="cl-fig"><span class="cl-stat">{coll["passed"]} of '
                     f'{coll["total"]} passed{cpct}</span>{notes}</span></li>')
    dropped_html = f'<p class="cl-dropped">{html.escape(dropped)}</p>' if dropped else ""
    return (
        '<section class="band" aria-label="Overall status"><div class="wrap band-grid">'
        '<div class="status">'
        f'<p class="headline"><span class="figure">{passed} of {total}</span>'
        f'<span class="fig-text">test cases passed in this run{pct}</span></p>'
        f'<p class="split">{failed} failed<span class="sep"> · </span>{incon} inconclusive'
        f'{blocked_part}{extra}</p>{outage}'
        f'{VIEW_SWITCH}</div>'
        f'<div class="coll-part"><ul class="coll-lines">{"".join(lines)}</ul>'
        f'{dropped_html}<p class="cl-note">{html.escape(OVERVIEW_NOTE)}</p></div>'
        '</div></section>'
    )


# ---------------------------------------------------------------------------
# Devices and tooltips
# ---------------------------------------------------------------------------


def device_phrase(info: dict) -> str:
    """"Emulator · Android 13", or "Phone (moto g24) · Android 14". The one name for a device:
    the passed-tests lists, the matrix column tooltips and the wallets note all use it."""
    device = str(info.get("device_name") or "").strip()
    os_part = " ".join(p for p in (str(info.get("platform") or "Android").strip(),
                                   str(info.get("platform_version") or "").strip()) if p)
    if not device:
        return os_part
    kind = "Emulator" if device.startswith("sdk_gphone") else f"Phone ({device})"
    return f"{kind} · {os_part}"


def _compared_entry(matrix: dict, history: list) -> Optional[dict]:
    compared = matrix.get("compared_to")
    return next((r for r in history if r.get("run_ts") == compared), None) if compared else None


def _device_was(wallet: str, info: dict, earlier: Optional[dict]) -> str:
    """The compared run's device phrase when it differs, or "" (also when it recorded none)."""
    was = ((earlier or {}).get("wallets") or {}).get(wallet)
    if not was or not (was.get("device_name") or was.get("platform_version")):
        return ""
    phrase = device_phrase(was)
    return phrase if phrase != device_phrase(info) else ""


def wallet_tip(col: dict, info: dict) -> list:
    """The lines of a wallet's tooltip: name, build, package, device, update. The matrix header
    and the passed-tests name share it."""
    note = " — no pytest report for this run" if col.get("no_report") else ""
    tip = [col["label"] + note]
    version = version_label(info)
    if version:
        tip.append(f"Build {version}")
    if info.get("package"):
        tip.append(info["package"])
    if info:
        tip.append(device_phrase(info))
    if info.get("updated"):
        tip.append(f"Updated during this run: "
                   f"{info.get('version_before')} → {info.get('version_after')}")
    elif info.get("update_available"):
        tip.append("A newer build was available and was not installed")
    return tip


def devices_note(matrix: dict, wallets: list, earlier: Optional[dict]) -> str:
    """The devices the wallets drawn in the matrix ran on. One device: one sentence (plus a
    clause for the compared run when some of them ran elsewhere then). Several: one sentence per
    device, largest group first. A wallet with no wallet_info is left out."""
    info = matrix.get("wallet_info") or {}
    keys = sorted({w for w in wallets if info.get(w)},
                  key=lambda w: (display_name(w).lower(), w))
    groups: dict = {}
    for w in keys:
        groups.setdefault(device_phrase(info[w]), []).append(display_name(w))
    for names in groups.values():
        names[:] = sorted(dict.fromkeys(names), key=str.lower)
    if not groups:
        return ""
    if len(groups) == 1:
        [phrase] = groups
        text = f"Every wallet shown ran on the same device: {phrase}."
        was = [_device_was(w, info[w], earlier) for w in keys]
        changed = [p for p in was if p]
        if changed:
            k, n = len(changed), len(keys)
            quant = "all of them" if k == n else f"{k}/{n} of them"
            where = changed[0] if len(set(changed)) == 1 else "a different device"
            text += (f" In the run of {_day(str(earlier.get('run_ts')))}, {quant} ran on "
                     f"{where}.")
        return text
    parts = []
    for phrase, names in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        parts.append(f"{who} ran on {phrase}.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Results by pair: one matrix across collections
# ---------------------------------------------------------------------------


def _outcome_td(cell: Optional[dict], compared: Optional[str] = None,
                blocked: Optional[tuple] = None, kind: str = "blocked",
                flow: str = "verification") -> str:
    """One matrix cell: the state glyph, plus why it failed and whether it only passed on a retry.

    The caption under the glyph (detailed view) is the short reason name; the full sentence and
    the exception headline go in the tooltip, so the table stays scannable but nothing is lost
    for a reader who wants the detail.
    """
    state = display_state(cell, kind if blocked is not None else False)
    if state == "none":
        return f'<td class="cell s-none" title="No test"><span class="mark">{SVG_NONE}</span></td>'

    if _uncounted(cell):
        # A framework failure: its own glyph, no tint, left out of every figure.
        state = "uncounted"
    cls = f"cell s-{state}"
    title = [STATE_LABEL[state]]
    caption = ""
    reason = cell.get("reason")
    if state == "blocked":
        title = [blocked_tip(blocked)]
        caption = f'<span class="reason detail-only">{BLOCKED_META["short"]}</span>'
    elif state == "undelivered":
        title = [undelivered_tip(flow)]
        caption = (f'<span class="reason detail-only">'
                   f'{html.escape(FAILURE_CATEGORIES["unroutable"]["short"])}</span>')
    elif reason:
        meta = FAILURE_CATEGORIES[reason]
        caption = f'<span class="reason detail-only">{html.escape(meta["short"])}</span>'
        title.append(f'{meta["label"]} — {meta["description"]}')
    if cell.get("detail"):
        title.append(cell["detail"])
    if cell.get("reached_label"):
        n = len(cell.get("steps") or [])
        title.append(f'Got as far as: {cell["reached_label"]} '
                     f'({n} step{"s" if n != 1 else ""} recorded).')
    if cell.get("flaky"):
        cls += " flaky"
        caption = '<span class="reason detail-only">on retry</span>'
        earlier = cell["attempts"] - 1
        title.append(f'Passed on attempt {cell["attempts"]} — '
                     f'{earlier} earlier attempt{"s" if earlier != 1 else ""} failed.')

    change = cell.get("change")
    marker = ""
    if change in CHANGES:
        note = CHANGES[change]["tooltip"].format(date=_day(compared) if compared else "")
        if change == "reason":
            was = cell.get("previous_reason")
            if was:
                note += f' (was: {FAILURE_CATEGORIES.get(was, {}).get("label", was)}).'
            else:
                note = CHANGES[change]["tooltip_unknown"]
        title.append(note)
        # Only a move between passing and not passing gets a marker. A first result or a
        # changed reason is not a state change; those stay in the tooltip.
        if change in ("fixed", "broke"):
            cls += f" change-{change}"
            marker = (f'<span class="chg chg-{change} detail-only" aria-hidden="true">'
                      f'{CHANGES[change]["glyph"]}</span>')

    return (f'<td class="{cls}" title="{html.escape(chr(10).join(title), quote=True)}">'
            f'<span class="mark">{STATE_SVG[state]}{marker}</span>{caption}</td>')


def _wallet_th(col: dict, info: dict, output_dir: Path, embed: bool) -> str:
    version = version_label(info)
    # version_support(): mark goes here when it is not "unknown" (deferred)
    version_support(col["wallet"], str(info.get("version_name") or "") or None)
    tip = wallet_tip(col, info)
    name = html.escape(display_name(col["wallet"]))
    if col.get("variant"):
        name += f'<span class="variant"> ({html.escape(col["variant"])})</span>'
    ver = ""
    if version:
        # The build number goes on phones, where it would widen the column.
        name_part = str(info.get("version_name") or "").strip()
        code = str(info.get("version_code") or "").strip()
        ver = (f'{html.escape(name_part)}<span class="ver-code"> ({html.escape(code)})</span>'
               if name_part and code else html.escape(version))
        ver = f'<span class="ver mono detail-only">{ver}</span>'
    return (f'<th scope="col" class="wcol" title="{html.escape(chr(10).join(tip), quote=True)}">'
            f'<span class="wlabel">{icon_html(col["wallet"], "wallets", output_dir, embed)}'
            f'<span class="wname">{name}</span></span>{ver}</th>')


def _row_total(matrix: dict, flow: str, agent: str):
    """A row's figure: its cells the report counts, so only the wallets the matrix shows."""
    run = ReportRun.of_matrix(matrix)
    cells = [c for col, c in _row_cells(matrix, flow, agent).items()
             if in_report(run, flow, agent, col)]
    return sum(_passed(c) for c in cells), len(cells)


def _collection_body(matrix: dict, coll: dict, keys: list, output_dir: Path,
                     embed: bool) -> str:
    """One collection's rows in the shared matrix: a band row, then its blocks."""
    span = len(keys) + 2
    compared = matrix.get("compared_to")
    cap = (f'<span class="cb-cap">{OTHER_CAPTION}</span>' if coll["name"] == OTHER else "")
    notes = ""
    if coll.get("uncounted"):
        notes += (f'<span class="cb-note" title="{html.escape(FRAMEWORK_TIP, quote=True)}">'
                  f'· {coll["uncounted"]} not counted</span>')
    run = ReportRun.of_matrix(matrix)
    body = [f'<tr class="coll-band"><th scope="rowgroup" colspan="{span}">'
            f'<span class="band-label"><span class="cb-name">{html.escape(coll["name"])}</span>'
            f'<span class="cb-stat">{stat(coll["passed"], coll["total"])} passed</span>{notes}'
            f'{cap}</span></th></tr>']
    for block in coll["blocks"]:
        tcap = (f'<span class="tb-cap mono detail-only">{html.escape(block["caption"])}</span>'
                if block["caption"] else "")
        body.append(f'<tr class="type-band"><th scope="rowgroup" colspan="{span}">'
                    f'<span class="band-label"><span class="tb-name">'
                    f'{html.escape(block["title"])}</span>{tcap}</span></th></tr>')
        for flow, agent in block["rows"]:
            data = matrix.get(flow) or {}
            passed, total = _row_total(matrix, flow, agent)
            role = (f' <span class="role">{ROLE_WORD[flow]}</span>' if coll["typed"] else "")
            cells = "".join(_outcome_td((data.get(k) or {}).get(agent), compared,
                                        run.blocked.get((flow, k, agent)),
                                        run.kind.get((flow, k, agent), "blocked"), flow)
                            for k in keys)
            body.append(
                '<tr class="agent">'
                f'<th scope="row" class="row-head" '
                f'title="{html.escape(display_name(agent), quote=True)}">'
                f'<span class="label">{icon_html(agent, "agents", output_dir, embed)}'
                f'<span class="lines"><span class="name">{html.escape(row_label(agent))}{role}</span>'
                f'<span class="m-total m-only">{passed}/{total} passed</span></span></span></th>'
                f'{cells}'
                f'<td class="rt">{stat(passed, total, pct=False)}'
                f'{_bar(passed, total, "bar-48")}</td></tr>'
            )
    return (f'<tbody class="coll" id="c-{coll["slug"]}">{"".join(body)}</tbody>')


def shown_reason_counts(matrix: dict, shown: set) -> dict:
    """reason_counts' rule (every cell with a reason), restricted to the cells in the matrix."""
    counts = {}
    run = ReportRun.of_matrix(matrix)
    for flow, col, agent, cell in _all_cells(matrix):
        if (flow, col, agent) in shown and cell.get("reason"):
            reason = ("blocked" if run.kind.get((flow, col, agent)) == "blocked"
                      else cell["reason"])
            counts[reason] = counts.get(reason, 0) + 1
    return counts


def _decorative(svg: str) -> str:
    """A glyph the text beside it already names: hidden from screen readers."""
    return re.sub(r' role="img" aria-label="[^"]*"', ' aria-hidden="true"', svg, count=1)


def render_key(matrix: dict, shown: set) -> str:
    failed = ('<span class="summary-only">the flow stopped; the detailed view says why.</span>'
              '<span class="detail-only">the flow stopped; the label under the mark says '
              'why.</span>')
    items = [
        (SVG_PASS, "Passed", html.escape("the whole flow completed.")),
        (SVG_FAIL, "Failed", failed),
        (SVG_INCON, "Inconclusive", html.escape(
            "the test saw neither a success nor an error before the wait ran out, or it ended "
            "on an error it could not classify. No verdict either way.")),
    ]
    # Only when the matrix draws such a cell: the key explains what is on screen.
    run = ReportRun.of_matrix(matrix)
    if any(key in shown for key in run.blocked):
        items.append((SVG_BLOCKED, "Blocked</strong> or <strong>not delivered",
                      html.escape(BLOCKED_KEY_TEXT)))
    if any(_uncounted(cell) for flow, col, agent, cell in _all_cells(matrix)
           if (flow, col, agent) in shown):
        items.append((SVG_UNCOUNTED, "Not counted", html.escape(
            "something on the testing side stopped the test, not the wallet. It counts in no "
            "figure.")))
    lis = [f'<li><span class="k-glyph">{_decorative(svg)}</span><span><strong>{term}</strong> — '
           f'{text}</span></li>' for svg, term, text in items]
    changes = ""
    compared = matrix.get("compared_to")
    if compared:
        changes = (
            '<ul class="key key-changes detail-only">'
            '<li><span class="k-glyph"><span class="chg chg-fixed">▲</span></span><span>'
            f'<strong>Started passing</strong> since the run of {html.escape(_day(compared))}'
            '</span></li>'
            '<li><span class="k-glyph"><span class="chg chg-broke">▼</span></span><span>'
            '<strong>Stopped passing</strong> since then</span></li></ul>')
    counts = shown_reason_counts(matrix, shown)
    entries = []
    for key, meta in FAILURE_CATEGORIES.items():
        n = counts.get(key)
        if n:
            entries.append(f'<div><dt>{html.escape(meta["label"])}</dt>'
                           f'<dd>{html.escape(meta["description"])} · {n} in the matrix</dd></div>')
        if key == "nothing_to_present" and counts.get("blocked"):
            entries.append(f'<div><dt>{BLOCKED_META["label"]}</dt>'
                           f'<dd>{html.escape(BLOCKED_META["description"])} · '
                           f'{counts["blocked"]} in the matrix</dd></div>')
    reasons = ""
    if entries:
        reasons = ('<div class="reason-key detail-only"><p class="caption">Why a test case did not '
                   'pass, counted over the test cases shown in the matrix.</p>'
                   f'<dl>{"".join(entries)}</dl></div>')
    return f'<div class="key-block"><ul class="key">{"".join(lis)}</ul>{changes}{reasons}</div>'


# Up to this many wallet columns the matrix fits the page without scrolling sideways, so its
# header can stick (desktop), or fits a 390px phone in the summary view (mobile).
FIT_DESKTOP_COLUMNS = 12
FIT_MOBILE_COLUMNS = 8


def render_results(matrix: dict, layout: list, shown: set, output_dir: Path, embed: bool,
                   history: Optional[list] = None) -> str:
    if not matrix.get("issuance_agents") and not matrix.get("verification_agents"):
        return ('<section class="sec" id="results"><h2>Results matrix</h2>'
                '<p class="empty">No issuance or verification tests found in this run.</p>'
                '</section>')
    keys = union_columns(matrix, layout)
    colls = [coll for coll in layout if coll["blocks"]]
    if not colls or not keys:
        return ('<section class="sec" id="results"><h2>Results matrix</h2>'
                '<p class="empty">No wallet passed a test case in this run.</p></section>')
    columns = {c["key"]: c for c in matrix.get("columns") or []}
    wallet_info = matrix.get("wallet_info") or {}
    head = ('<tr><th scope="col" class="corner"><span class="sr-only">Issuer or verifier</span></th>'
            + "".join(_wallet_th(columns[k], wallet_info.get(columns[k]["wallet"]) or {},
                                 output_dir, embed) for k in keys)
            + '<th scope="col" class="rt-head"><span>Passed</span></th></tr>')
    fit = " ".join(cls for cls, limit in (("fit-desktop", FIT_DESKTOP_COLUMNS),
                                          ("fit-mobile", FIT_MOBILE_COLUMNS))
                   if len(keys) <= limit)
    bodies = "".join(_collection_body(matrix, coll, keys, output_dir, embed) for coll in colls)
    note = devices_note(matrix, list(dict.fromkeys(columns[k]["wallet"] for k in keys)),
                        _compared_entry(matrix, history or []))
    note = f'<p class="caption devices-note detail-only">{html.escape(note)}</p>' if note else ""
    return (
        '<section class="sec" id="results"><h2>Results matrix</h2>'
        f'{render_key(matrix, shown)}'
        f'<div class="matrix-frame"><div class="matrix-wrap {fit}"><table class="matrix">'
        f'<thead>{head}</thead>{bodies}</table></div></div>{note}</section>'
    )


# ---------------------------------------------------------------------------
# Where the flow broke down
# ---------------------------------------------------------------------------


def stage_breakdown(matrix: dict, only: Optional[set] = None) -> dict:
    """Where each cell stopped, per suite: {suite: {"stages": {step: {"n", "reasons"}},
    "done", "off_flow", "off_reasons"}}.

    A cell is placed by flow_step(): one step on from the furthest step the run recorded for it.
    With `only`, counts just those (flow, column, agent) cells: the page passes the cells shown
    in the matrix.
    """
    out = {}
    run = ReportRun.of_matrix(matrix)
    for suite, _ in SUITES:
        stages = {key: {"n": 0, "reasons": {}} for key in SUITE_STEPS[suite]}
        done = 0
        off_reasons = {}
        for col, agents in matrix.get(suite, {}).items():
            for agent, cell in agents.items():
                # Every pass, fail and error, framework failures included: they are left out of
                # the totals, but the flow line places them off the line and says so under it.
                if not cell or cell.get("outcome") not in COUNTED_OUTCOMES:
                    continue
                if only is not None and (suite, col, agent) not in only:
                    continue
                if cell.get("outcome") == "Passed":
                    done += 1
                    continue
                reason = cell.get("reason")
                if run.kind.get((suite, col, agent)) == "blocked":
                    reason = "blocked"      # placed like any no-match cell (flow_step)
                step = flow_step(cell, suite)
                if step is None:
                    off_reasons[reason] = off_reasons.get(reason, 0) + 1
                    continue
                stages[step]["n"] += 1
                if reason:
                    stages[step]["reasons"][reason] = stages[step]["reasons"].get(reason, 0) + 1
        out[suite] = {"stages": stages, "done": done, "off_flow": sum(off_reasons.values()),
                      "off_reasons": off_reasons}
    return out


def _flow_row(suite: str, title: str, data: dict) -> str:
    """One suite's walk through its own flow, left to right."""
    stages, done = data["stages"], data["done"]
    nodes = []
    for key, meta in FLOW_STAGES:
        if not stage_applies(meta, suite):
            continue
        label = stage_text(meta, "label", suite)
        n = stages[key]["n"]
        reasons = sorted(stages[key]["reasons"].items(), key=lambda kv: (-kv[1], kv[0]))
        lines = "".join(f'<span class="s-reason">{count} '
                        f'{html.escape(reason_meta(r)["short"])}</span>'
                        for r, count in reasons)
        tip = [f'{label} — {stage_text(meta, "caption", suite)}.']
        tip.append(f'{n} {title.lower()} test case{"s" if n != 1 else ""} stopped here.'
                   if n else f'No {title.lower()} test case shown stopped here.')
        count_html = (f'<span class="n">{n}</span><span class="unit">stopped</span>'
                      if n else '<span class="n none">&mdash;</span>')
        nodes.append(
            f'<li class="stage {"stopped" if n else "clear"}" '
            f'title="{html.escape(chr(10).join(tip), quote=True)}">'
            '<span class="dot"></span>'
            f'<span class="s-label">{html.escape(label)}</span>'
            f'<span class="s-count">{count_html}</span>'
            + (f'<span class="s-reasons">{lines}</span>' if lines else "")
            + "</li>"
        )
    tip = f'{done} {title.lower()} test case{"s" if done != 1 else ""} completed the flow.'
    nodes.append(
        f'<li class="stage done" title="{html.escape(tip, quote=True)}">'
        '<span class="dot"></span>'
        '<span class="s-label">Complete</span>'
        f'<span class="s-count"><span class="n">{done}</span>'
        '<span class="unit">passed</span></span></li>'
    )
    return (f'<div class="flow-row"><div class="flow-suite">{html.escape(title)}</div>'
            f'<ol class="stages">{"".join(nodes)}</ol></div>')


def _off_line_note(data: dict) -> str:
    off = {}
    for suite, _ in SUITES:
        for reason, n in data[suite]["off_reasons"].items():
            off[reason] = off.get(reason, 0) + n
    total = sum(off.values())
    if not total:
        return ""
    one = total == 1
    head = f'{total} test case{" is" if one else "s are"} not on the lines above: '
    if set(off) <= set(OFF_FLOW_REASONS):
        tail = ("the testing side stopped it, not the wallet." if one else
                "the testing side stopped them, not the wallets.")
    else:
        tail = f'the run did not record how far {"it" if one else "they"} got.'
    return f'<p class="caption off-line">{head}{tail}</p>'


def render_flow_line(matrix: dict, shown: Optional[set] = None) -> str:
    """One horizontal walk per suite, marking where the test cases shown stopped.

    The matrix says which pairs failed; this says *where*, from the step each test recorded as
    reached. Reading left to right is reading the protocol in order, so a cluster on one step
    points at one shared problem. Each line shows only the steps its own flow has.
    """
    data = stage_breakdown(matrix, shown)
    active = sum(d["done"] + d["off_flow"] + sum(v["n"] for v in d["stages"].values())
                 for d in data.values())
    if not active:
        return ""
    rows = "".join(_flow_row(suite, title, data[suite]) for suite, title in SUITES)
    return (
        '<section class="sec flowline detail-only" id="flow"><h2>Where the flow broke down</h2>'
        '<p class="caption">Each line follows one kind of test through its steps, left to right. '
        'The number under a step counts the test cases shown in the matrix that reached the step '
        'before it and went no further, as the run recorded it. The last step counts those that '
        'passed.</p>'
        f'{rows}{_off_line_note(data)}</section>'
    )


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def _change_sentences(matrix: dict, earlier: Optional[dict] = None) -> str:
    """Two lines in figures: the test cases both runs had, and the ones new in this run. A line
    with no test case drops. `earlier` is the compared run's record, for the note on pairs that
    run's report left out."""
    if not matrix.get("compared_to"):
        return ""
    # The set is today's matrix: every pair the report counts now falls in exactly one line, so
    # the lines add up to the headline. "In both runs" takes a pair counted then, whether or not
    # that run's report left it out: its earlier result is a fact, and comparing it shows what
    # changed since.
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
    day = html.escape(_day(matrix["compared_to"]))
    lines = []
    if both:
        lines.append(f'<strong>In both runs:</strong> {both} test case{"s" if both != 1 else ""}. '
                     f'Passed now {stat(both_pass, both)}, then {stat(then, both)}.')
    out = "".join(f'<p class="lead-s">{line}</p>' for line in lines)
    if left_then:
        out += (f'<p class="caption">{left_then} of the {both} were left out of the report of '
                f'{day}, because their wallet, issuer or verifier passed nothing then; they are '
                'compared here so that a change since then shows.</p>')
    if new:
        out += (f'<p class="lead-s"><strong>New in this run:</strong> {new} test '
                f'case{"s" if new != 1 else ""}. Passed {stat(new_pass, new)}.</p>')
    if stopped_then:
        one = stopped_then == 1
        out += (f'<p class="caption">{stopped_then} more test case{"" if one else "s"} ran in both '
                f'runs, but the run of {day} counted {"it" if one else "them"} in no figure.</p>')
    return out


def _move_list(title: str, items: list, multi: bool) -> str:
    parts = [f'<div class="move-list"><h4>{html.escape(title)} ({len(items)})</h4>']
    if not items:
        parts.append('<p class="none">None.</p>')
    current = None
    open_ul = False
    for coll, text in items:
        if multi and coll != current:
            if open_ul:
                parts.append("</ul>")
            parts.append(f'<p class="mini-label">{html.escape(coll)}</p>')
            current = coll
            open_ul = False
        if not open_ul:
            parts.append("<ul>")
            open_ul = True
        parts.append(f"<li>{html.escape(text)}</li>")
    if open_ul:
        parts.append("</ul>")
    parts.append("</div>")
    return "".join(parts)


def _moves(matrix: dict, layout: list) -> str:
    if not matrix.get("compared_to"):
        return ""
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
                    text = f"{row_label(agent)} {ROLE_WORD[flow]} — {labels.get(col, col)}"
                    (started if change == "fixed" else stopped).append((coll["name"], text))
    multi = len({c for c, _ in started + stopped}) > 1
    return ('<div class="moves">'
            + _move_list("Started passing", started, multi)
            + _move_list("Stopped passing", stopped, multi)
            + "</div>")


def _date_range(first_ts: str, last_ts: str) -> str:
    """"29 Jun to 6 Sep 2026", with the year once when both dates share it."""
    a, b = _day(first_ts), _day(last_ts)
    a_parts, b_parts = a.rsplit(" ", 1), b.rsplit(" ", 1)
    if len(a_parts) == 2 and len(b_parts) == 2 and a_parts[1] == b_parts[1]:
        a = a_parts[0]
    return f"{a} to {b}"


# ---------------------------------------------------------------------------
# History: count bars (small multiples, inline SVG, no script)
# ---------------------------------------------------------------------------
# One stacked bar per run on a count axis: passed, failed, no verdict (Inconclusive and Blocked).
# The height is the number of test cases the run's matrix counted, so a run that tested fewer
# shows a shorter bar. Shown: the last 7 days, and earlier runs where something changed a lot.
WEEK_DAYS = 7
MAJOR_SHARE = 0.2           # test cases or passes moved by a fifth or more ...
MAJOR_PASSES = 3            # ... and passes by at least this many
MAX_EARLIER = 6             # earlier runs shown, the most recent ones
MAX_SLOTS = 24              # bars and breaks in one chart
MAX_WEEK_RUNS = 14          # the week's runs kept when even the week would not fit
BAR_STEPS = (5, 10, 20, 25, 50, 100, 200, 250, 500)
BAR_ROWS = 6                # at most this many steps on the count axis
BAR_TOP = 4                 # padding above a plot (px)
BRACKET_PAD = 20            # room for the "last 7 days" bracket on the All panel (px)
ALL_PLOT = 160              # height of the All panel's plot (px)
GLYPH_LABEL = {"no result": "no result", "nothing passed": "nothing passed"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
NBSP = "\u00a0"
TREND_ALL = "All collections"
SEGMENTS = (("pass", "passed"), ("fail", "failed"), ("none", "no verdict"))

CHART_CAPTION_SUMMARY = (
    "Test cases counted in each run of the last 7 days: passed, failed and no verdict (grey: "
    "inconclusive, blocked and not delivered). A bar's height is the number of test "
    "cases counted, so a run that tested fewer shows a shorter bar. A wallet, issuer or "
    "verifier that passed nothing in a run is left out of that run's bar; the detailed view's "
    "run history names it as dropped out.")
CHART_CAPTION_DETAILED = (
    "Test cases counted per run: passed, failed and no verdict (grey: inconclusive, blocked "
    "and not delivered). A bar's height is the number of test cases counted, so a "
    "change in what was tested, or a wallet, issuer or verifier that dropped out, shows as a "
    "change in height. Shown: the last 7 days, and before that the runs where a collection "
    "joined or left, a wallet dropped out, came back or joined, or the number of test cases or passes "
    "changed by a fifth or more; ⫽ marks runs not shown. A wallet, issuer or verifier that "
    "passed nothing in a run is left out of that run's bar; the run history names it as "
    "dropped out. Tests stopped by the testing side are not counted.")
NOTES_CAPTION = (" Numbered lines under the All collections panel mark testing-tool updates; the "
                 "testing tool changelog below lists them.")
NO_WEEK_NOTE = ("No other run in the last 7 days; the detailed view shows the earlier runs.")


def _run_dt(run_ts: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(run_ts), "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        return None


def _d_mon(dt: datetime) -> str:
    return f"{dt.day} {MONTHS[dt.month - 1]}"


def _nb_day(ts: str) -> str:
    """A date that never breaks across lines: "24 Nov 2026" with no-break spaces."""
    return _day(ts).replace(" ", NBSP)


def chart_runs(history: list, current_ts: str, groups: dict, type_of=None) -> list:
    """Every recorded run up to the current one, oldest first, counted as the whole page counts
    it: {"ts", "dt", "figs" (run_figures), "all": (passed, failed, no verdict), "total",
    "bar": whether it has a bar, "gap": run_gap(), "outage"}. The current run is counted from the
    same stored cells as the rest. "ref" is the run it is compared with (the nearest earlier one
    with a bar that is not an outage) and "drop" what dropped out and came back against it
    (dropouts())."""
    runs = []
    for entry in sorted((r for r in history if str(r.get("run_ts")) <= str(current_ts)),
                        key=lambda r: str(r.get("run_ts"))):
        dt = _run_dt(entry.get("run_ts"))
        if dt is None:
            continue
        figs = run_figures(entry, groups, type_of)
        total = sum(figs["all"])
        runs.append({"ts": str(entry["run_ts"]), "dt": dt, "entry": entry, "figs": figs,
                     "all": figs["all"], "total": total, "bar": total > 0,
                     "gap": run_gap(entry, type_of),
                     "outage": is_outage(figs["errors"], figs["ran"]),
                     "ents": run_entities(entry, groups, type_of)})
    # What dropped out and came back, against the nearest earlier run with a bar that is not an
    # outage (R'); an outage run has no such list.
    for i, run in enumerate(runs):
        ref = None
        if run["bar"] and not run["outage"]:
            ref = next((q for q in reversed(runs[:i]) if q["bar"] and not q["outage"]), None)
        run["ref"] = ref
        run["drop"] = (dropouts(run["ents"], ref["ents"]) if ref else
                       {"out": [], "back": [], "joined": [], "out_wallets": [],
                        "back_wallets": [], "joined_wallets": []})
    return runs


def _moved(now: int, before: int, floor: int = 0) -> bool:
    return abs(now - before) >= max(floor, MAJOR_SHARE * max(now, before)) and now != before


def _names(names: list) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def major_change(run: dict, before: dict) -> list:
    """Why `run` is a major change against `before` (the nearest earlier run with a bar that is
    not an outage), as short phrases; empty when it is not one. Last: wallets that dropped out
    of the run or came back (run["drop"]; agents do not count)."""
    why = []
    if run["figs"]["colls"] and before["figs"]["colls"]:
        now, was = set(run["figs"]["colls"]), set(before["figs"]["colls"])
        for names, verb in ((now - was, "joined"), (was - now, "left")):
            if names:
                ordered = [n for n in list(run["figs"]["colls"]) + list(before["figs"]["colls"])
                           if n in names]
                ordered = list(dict.fromkeys(ordered))
                why.append(f'{" and ".join(ordered)} {verb}')
    if _moved(run["total"], before["total"]):
        why.append(f'test cases {before["total"]} → {run["total"]}')
    if _moved(run["all"][0], before["all"][0], MAJOR_PASSES):
        why.append(f'passed {before["all"][0]} → {run["all"][0]}')
    drop = run.get("drop") or {}
    if drop.get("out_wallets"):
        why.append(f'{_names(drop["out_wallets"])} dropped out')
    if drop.get("back_wallets"):
        why.append(f'{_names(drop["back_wallets"])} back')
    if drop.get("joined_wallets"):
        why.append(f'{_names(drop["joined_wallets"])} joined')
    return why


def chart_selection(runs: list, week_only: bool = False) -> dict:
    """Which runs the chart shows: {"shown": [run], "week": {ts}, "why": {ts: phrases}, "breaks":
    {ts of the shown run a break sits before: [skipped runs]}, "trig": {ts: phrases} for every
    run with a bar that fired a trigger against its comparison run (week runs included)}.

    The last 7 days always; with `week_only` nothing else. Otherwise also older runs that are a
    major change (major_change) against the nearest earlier run with a bar, outages being neither
    candidates nor comparisons: the most recent MAX_EARLIER of them, fewer when the chart would
    pass MAX_SLOTS (the oldest go first, then the week is cut to its latest MAX_WEEK_RUNS)."""
    if not runs:
        return {"shown": [], "week": set(), "why": {}, "breaks": {}, "trig": {}}
    now = runs[-1]["dt"]
    week = [r for r in runs if now - r["dt"] <= timedelta(days=WEEK_DAYS)]
    why, earlier, trig = {}, [], {}
    for run in runs:
        if run["bar"] and not run["outage"] and run.get("ref"):
            reasons = major_change(run, run["ref"])
            if reasons:
                trig[run["ts"]] = reasons
    if not week_only:
        for run in runs:
            if run not in week and run["ts"] in trig:
                earlier.append(run)
                why[run["ts"]] = trig[run["ts"]]
        earlier = earlier[-MAX_EARLIER:]
    index = {r["ts"]: i for i, r in enumerate(runs)}

    def build(chosen):
        out, breaks = sorted(chosen, key=lambda r: r["ts"]), {}
        if week_only:
            return out, breaks
        prev = -1
        for r in out:
            skipped = runs[prev + 1:index[r["ts"]]]
            if skipped:
                breaks[r["ts"]] = skipped
            prev = index[r["ts"]]
        return out, breaks

    shown, breaks = build(earlier + week)
    while len(shown) + len(breaks) > MAX_SLOTS and earlier:
        earlier = earlier[1:]
        shown, breaks = build(earlier + week)
    if len(shown) + len(breaks) > MAX_SLOTS:
        week = week[-MAX_WEEK_RUNS:]
        shown, breaks = build(week)
    return {"shown": shown, "week": {r["ts"] for r in week},
            "why": {r["ts"]: why[r["ts"]] for r in shown if r["ts"] in why}, "breaks": breaks,
            "trig": trig}


def bar_step(biggest: int) -> int:
    """The count axis step: the smallest of BAR_STEPS giving at most BAR_ROWS steps."""
    return next((s for s in BAR_STEPS if -(-biggest // s) <= BAR_ROWS), BAR_STEPS[-1])


def _plural(n: int, word: str = "test case") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _split_text(figs: tuple) -> str:
    return f"{figs[0]} passed, {figs[1]} failed, {figs[2]} no verdict"


def _bar_title(run: dict, label: str, figs: tuple, why: list, unc: int = 0,
               drop: Optional[dict] = None, week: bool = False) -> str:
    """The bar's tooltip. `unc`: test cases stopped by the testing side in this panel; `drop`:
    the run's dropped-out / back lists (All panel only); `why`: the triggers, which for a week
    run follow "last 7 days" and for an earlier run follow "shown because"."""
    total = sum(figs)
    text = (f'{_run_date(run["ts"])} · {label}: {_split_text(figs)}, {_plural(total)} '
            f'({_pct(figs[0], total)}% passed)')
    if unc:
        text += f' · {unc} not counted'
    if drop and drop["out"]:
        text += f' · dropped out: {", ".join(drop["out"])}'
    if drop and drop["back"]:
        text += f' · back: {", ".join(drop["back"])}'
    if drop and drop.get("joined"):
        text += f' · joined: {", ".join(drop["joined"])}'
    if why:
        text += (f' · last 7 days · {"; ".join(why)}' if week
                 else f' · shown because {"; ".join(why)}')
    return text


def _glyph_title(run: dict) -> str:
    figs = run["figs"]
    if run["outage"]:
        return (f'{_run_date(run["ts"])} · outage: {figs["errors"]} of {figs["ran"]} test cases '
                'ended in an error, which points to the test environment, not the wallets.')
    kind, n = run["gap"]
    if kind == "nothing passed":
        return f'{_run_date(run["ts"])} · nothing passed in {_plural(n)}.'
    tail = f': all {n} were skipped.' if n else '.'
    return f'{_run_date(run["ts"])} · no test case counted{tail}'


def _break_title(skipped: list) -> str:
    first, last = skipped[0]["ts"], skipped[-1]["ts"]
    n = len(skipped)
    where = _day(first) if first[:10] == last[:10] else _date_range(first, last)
    text = f"{_plural(n, 'run')} not shown: {where}"
    kinds = []
    outages = sum(r["outage"] for r in skipped)
    nothing = sum(1 for r in skipped if r["gap"] and not r["outage"] and r["gap"][0] == "nothing passed")
    none = sum(1 for r in skipped if r["gap"] and not r["outage"] and r["gap"][0] == "no result")
    if none:
        kinds.append(f"{none} with no result")
    if nothing:
        kinds.append(f"{nothing} where nothing passed")
    if outages:
        kinds.append(f"{outages} outage" + ("" if outages == 1 else "s"))
    if kinds:
        text += ", including " + " and ".join(kinds)
    return text


def _slot_x(i: int, n: int) -> str:
    return f"{(i + 0.5) / n * 100:.2f}%"


def _glyph(kind: str, x: str, y: float, title: str) -> str:
    """A baseline glyph in a slot with no bar: ○ no result, × nothing passed, ◇ outage."""
    if kind == "outage":
        shape = ('<path d="M0 -5L5 0L0 5L-5 0Z" fill="none" stroke="var(--incon)" '
                 'stroke-width="1.5"/>')
    elif kind == "nothing passed":
        shape = ('<path d="M-4 -4L4 4M4 -4L-4 4" fill="none" stroke="var(--muted)" '
                 'stroke-width="1.5" stroke-linecap="round"/>')
    else:
        shape = '<circle r="4.5" fill="none" stroke="var(--muted)" stroke-width="1.5"/>'
    return (f'<svg class="gl gl-{slugify(kind)}" x="{x}" y="{y:.1f}" width="1" height="1" '
            f'overflow="visible"><title>{html.escape(title)}</title>{shape}</svg>')


def _bar_panel(name: str, slots: list, sel: dict, current_ts: str, step: int, k: float,
               detailed: bool, desc_tail: str, view: str, strip: str = "") -> str:
    """One series' panel. `slots`: [("run", run) | ("break", skipped runs)] in x order."""
    is_all = name == TREND_ALL
    n = len(slots)
    label = "all collections" if is_all else name
    values = []                                # per slot: (passed, failed, no verdict) or None
    for kind, item in slots:
        if kind == "run":
            values.append(item["all"] if is_all and item["bar"] else
                          (None if is_all else item["figs"]["colls"].get(name)))
        else:
            values.append(None)
    biggest = max((sum(v) for v in values if v), default=0)
    nice = max(step, -(-biggest // step) * step)
    steps = nice // step
    height = k * nice
    bracket = is_all and detailed
    top = BAR_TOP + (BRACKET_PAD if bracket else 0)

    def y(v: float) -> float:
        return top + k * (nice - v)

    grid, ylabels = [], []
    for j in range(steps + 1):
        v = j * step
        cls = ' class="base"' if j == 0 else ""
        grid.append(f'<line{cls} x1="0" x2="100%" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
        if steps <= 4 or j % 2 == 0:
            ylabels.append(f'<span style="top:{y(v) - 6:.1f}px">{v}</span>')

    bars, labels, glyphs, hits, xlabels = [], [], [], [], []
    # On a phone about 18px per slot is the narrowest that holds a two-digit day, so a label is
    # placed greedily by priority (this run, the first run of each month, the break labels, then
    # the rest left to right) and only when no placed label sits in the next slot either side.
    # The bars and their tooltips stay.
    order, seen_months = [], set()
    firsts = []
    for i, (kind, item) in enumerate(slots):
        if kind == "run" and (item["dt"].year, item["dt"].month) not in seen_months:
            seen_months.add((item["dt"].year, item["dt"].month))
            firsts.append(i)
    order += [i for i, (kind, item) in enumerate(slots)
              if kind == "run" and item["ts"] == current_ts]
    order += firsts
    order += [i for i, (kind, _) in enumerate(slots) if kind == "break"]
    order += range(n)
    placed = set(range(n)) if n <= 13 else set()    # 13 slots of 18px fit on a phone
    for i in order:
        if i not in placed and i - 1 not in placed and i + 1 not in placed:
            placed.add(i)

    def keep_m(i: int) -> str:
        return "" if i in placed else " x-skip"
    month_seen, after_break = None, True
    phone_months = {}
    week_idx = [i for i, (kind, item) in enumerate(slots) if kind == "run"
                and item["ts"] in sel["week"]]
    for i, ((kind, item), val) in enumerate(zip(slots, values)):
        cx = _slot_x(i, n)
        left, width = f"{i / n * 100:.2f}%", f"{100 / n:.2f}%"
        if kind == "break":
            k_runs = len(item)
            title = _break_title(item)
            glyphs.append(
                f'<svg class="gl gl-break" x="{cx}" y="{top + height:.1f}" width="1" height="1" '
                f'overflow="visible"><title>{html.escape(title)}</title>'
                '<path d="M-5 4L-1 -4M1 4L5 -4" fill="none" stroke="var(--muted)" '
                'stroke-width="1.5"/></svg>')
            hits.append(f'<rect class="hit" x="{left}" y="{top - 4}" width="{width}" '
                        f'height="{height + 8:.1f}"><title>{html.escape(title)}</title></rect>')
            xlabels.append(f'<span class="bk{keep_m(i)}" style="left:{(i + .5) / n * 100:.2f}%">'
                           f'<span class="bk-d">+{_plural(k_runs, "run")}</span>'
                           f'<span class="bk-m">+{k_runs}</span></span>')
            after_break = True
            continue
        run = item
        in_week = run["ts"] in sel["week"]
        why = sel["trig"].get(run["ts"], []) if in_week else sel["why"].get(run["ts"], [])
        dt = run["dt"]
        month = (dt.year, dt.month)
        show_month = after_break or month != month_seen
        month_seen, after_break = month, False
        xlabels.append((i, dt, show_month, keep_m(i)))
        now = run["ts"] == current_ts
        if val is None:
            if (run["gap"] or run["outage"]) and (
                    not run["outage"] or is_all or name in run["figs"]["ran_colls"]):
                gk = "outage" if run["outage"] else run["gap"][0]
                gt = _glyph_title(run)
                hits.append(f'<rect class="hit" x="{left}" y="{top - 4}" width="{width}" '
                            f'height="{height + 8:.1f}"><title>{html.escape(gt)}</title></rect>')
                glyphs.append(_glyph(gk, cx, top + height - 9, gt))
                if is_all:
                    text = "outage" if gk == "outage" else GLYPH_LABEL[gk]
                    cls = "bl bl-x bl-w" + (" bl-out" if gk == "outage" else "")
                    labels.append(f'<text class="{cls}" x="{cx}" y="{top + height - 22:.1f}" '
                                  f'text-anchor="middle">{html.escape(text)}</text>')
            continue
        passed, failed, none = val
        total = passed + failed + none
        unc = (run["figs"]["uncounted"] if is_all
               else run["figs"]["uncounted_colls"].get(name, 0))
        title = _bar_title(run, label, val, why, unc, run["drop"] if is_all else None, in_week)
        hits.append(f'<rect class="hit" x="{left}" y="{top - 4}" width="{width}" '
                    f'height="{height + 8:.1f}"><title>{html.escape(title)}</title></rect>')
        lo = 0
        for amount, (cls, _) in zip(val, SEGMENTS):
            hi = lo + amount
            if amount:
                y1, y2 = y(hi), y(lo)
                if y2 - y1 > 2:
                    y1 += 1
                bars.append(f'<line class="seg seg-{cls}" x1="{cx}" x2="{cx}" y1="{y1:.1f}" '
                            f'y2="{y2:.1f}"/>')
            lo = hi
        text_y = y(total) - 4
        extra = ""
        if run["outage"]:
            # In a collection panel only when the collection has a bar in the run (it had cells).
            ot = _glyph_title(run)
            glyphs.append(_glyph("outage", cx, y(total) - 9, ot))
            text_y = y(total) - 18
            if is_all:
                extra = (f'<text class="bl bl-x bl-w bl-out" x="{cx}" y="{text_y - 12:.1f}" '
                         'text-anchor="middle">outage</text>')
        cls = "bl bl-now" if now else ("bl bl-d bl-x" if n <= 12 else ("bl bl-x" if n <= 22 else "bl bl-none"))
        if i == n - 1:
            # The last slot's label would run past the plot: end it at the bar's centre (always
            # when slots are narrow, and on phones).
            cls += " bl-end" if n > 12 else " bl-endm"
        labels.append(f'<text class="{cls}" x="{cx}" y="{text_y:.1f}" text-anchor="middle">'
                      f'{passed}/{total}</text>' + extra)

    # Desktop: the month on the first run of each month and after each break. Phone: after the
    # thinning, on the first label still visible of each month and the first visible after a
    # break; of two labels one slot apart that both show one, the earlier drops it (a month name
    # is 24px wide, the later one, nearer this run, stays).
    seen_m, fresh, last_vis = None, True, None
    for pos, item in enumerate(xlabels):
        if isinstance(item, str):
            fresh = True
            continue
        i, dt, show_month, skip = item
        if skip:
            continue
        month = (dt.year, dt.month)
        phone_months[pos] = fresh or month != seen_m
        seen_m, fresh = month, False
        if (last_vis is not None and phone_months[last_vis] and phone_months[pos]
                and i - xlabels[last_vis][0] < 2):
            phone_months[last_vis] = False
        last_vis = pos
    final = []
    for pos, item in enumerate(xlabels):
        if isinstance(item, str):
            final.append(item)
            continue
        i, dt, show_month, skip = item
        mon = html.escape(MONTHS[dt.month - 1])
        d2 = (f'<span class="d2 d2-d">{mon if show_month else ""}</span>'
              f'<span class="d2 d2-p">{mon if phone_months.get(pos) else ""}</span>')
        final.append(f'<span class="dl{skip}" style="left:{(i + .5) / n * 100:.2f}%">'
                     f'<span class="d1">{dt.day}</span>{d2}</span>')
    xlabels = final
    bracket_svg = ""
    if bracket and week_idx:
        x0, x1 = week_idx[0] / n * 100, (week_idx[-1] + 1) / n * 100
        # A short week cannot hold the words: end them at the bracket's right edge.
        mid, anchor = ((x0 + x1) / 2, "middle") if x1 - x0 >= 40 else (x1, "end")
        bracket_svg = (f'<g class="week" aria-hidden="true"><line x1="{x0:.2f}%" x2="{x1:.2f}%" '
                       f'y1="14" y2="14"/><line x1="{x0:.2f}%" x2="{x0:.2f}%" y1="14" y2="18"/>'
                       f'<line x1="{x1:.2f}%" x2="{x1:.2f}%" y1="14" y2="18"/>'
                       f'<text x="{mid:.2f}%" y="9" text-anchor="{anchor}">last 7 days</text></g>')

    # Heading: this run's split, count first as a bar reads.
    runs_here = [item for kind, item in slots if kind == "run"]
    current = next((r for r in runs_here if r["ts"] == current_ts), None)
    cur_val = None
    if current:
        cur_val = current["all"] if is_all and current["bar"] else \
            (None if is_all else current["figs"]["colls"].get(name))
    clauses = []
    if cur_val:
        clauses = [f"{cur_val[0]} passed", f"\u00b7 {cur_val[1]} failed",
                   f"\u00b7 {cur_val[2]} no verdict, {sum(cur_val)} in this run"]
        cur_unc = (current["figs"]["uncounted"] if is_all
                   else current["figs"]["uncounted_colls"].get(name, 0))
        if cur_unc:
            clauses.append(f"\u00b7 {cur_unc} not counted")
    else:
        prior = [(r, v) for (kind, r), v in zip(slots, values) if kind == "run" and v]
        if prior:
            r, v = prior[-1]
            clauses = ["not in this run;", f"last run {_nb_day(r['ts'])}:",
                       f"{v[0]} passed", f"\u00b7 {v[1]} failed", f"\u00b7 {v[2]} no verdict"]
        elif current and current["gap"]:
            clauses = [run_gap_text(current["gap"])]
    # Clauses never break inside; the line breaks only in the plain spaces between them.
    note = " ".join(f'<span class="tr-clause">{html.escape(c)}</span>' for c in clauses)
    if name == OTHER:
        note += f'<span> · {html.escape(OTHER_CAPTION)}</span>'
    key = ""
    if is_all:
        key = ('<span class="tr-key"><span class="k-pass">■</span> passed '
               '<span class="k-fail">■</span> failed '
               '<span class="k-none">■</span> no verdict</span>')
    head = (f'<p class="tr-head"><span class="tr-name">{html.escape(name)}</span> '
            f'<span class="tr-note">{note}</span>{key}</p>')
    slug = ("all" if is_all else slugify(name)) + f"-{view}"
    w, m = len(week_idx), len(runs_here) - len(week_idx)
    where = (f"{_plural(len(runs_here), 'run')} shown in the last 7 days" if not m and
             not detailed else
             f"{_plural(len(runs_here), 'run')} shown: {w} in the last 7 days and "
             f"{_plural(m, 'earlier run')} with major changes")
    desc = f"{where}. {desc_tail}" if is_all else f"{where}."
    if not is_all and cur_val:
        desc = (f"{where}. This run: {_split_text(cur_val)}, {_plural(sum(cur_val))}.")
    title_text = f"Test cases per run, {'all collections' if is_all else name}"
    svg_h = top + height + 12
    thin = " thin" if n > 15 else ""
    return (
        f'<div class="tr-panel">{head}<div class="tr-row">'
        f'<div class="tr-y" aria-hidden="true" style="height:{svg_h:.1f}px">{"".join(ylabels)}'
        '</div>'
        f'<svg class="tr-plot{thin}" width="100%" height="{svg_h:.1f}" role="img" '
        f'aria-labelledby="tb-{slug}-t tb-{slug}-d">'
        f'<title id="tb-{slug}-t">{html.escape(title_text)}</title>'
        f'<desc id="tb-{slug}-d">{html.escape(desc)}</desc>'
        f'<g class="grid" aria-hidden="true">{"".join(grid)}</g>{bracket_svg}'
        f'<g class="hits">{"".join(hits)}</g>'
        f'<g class="bars">{"".join(bars)}</g>'
        f'<g class="blabels" aria-hidden="true">{"".join(labels)}</g>'
        f'<g class="glyphs">{"".join(glyphs)}</g></svg></div>'
        f'<div class="tr-row tr-xaxis" aria-hidden="true"><span></span>'
        f'<div class="tr-x">{"".join(xlabels)}</div></div>{strip}</div>'
    )


# ---------------------------------------------------------------------------
# Testing-tool changelog, read from the repository's annotated git tags
# ---------------------------------------------------------------------------
# The tester repo is tagged when the testing tool is updated for a wallet's new version. An
# annotated tag's date is the day the update went into use; its message's first line is the note
# shown, and "wallet: <key> <version> [from YYYY-MM-DD]" lines say which wallet versions it
# covers (see the README, "Tag format for the report's changelog"). Nothing here may fail the
# report: every problem is "no entries".
TOOL_NOTE_MAX = 100
NOTE_PX = 680               # the plot's nominal width, for the strip's lane arithmetic
NOTE_LANE = 12              # px per lane in the strip
NOTE_LANES = 3
WALLET_LINE_RE = re.compile(
    r"^\s*wallet:\s*(\S+)\s+(\S+)(?:\s+from\s+(\d{4}-\d{2}-\d{2}))?\s*$", re.IGNORECASE)


def parse_tag_message(message: str) -> tuple:
    """(note, [(wallet key, version, from date or None)]) of an annotated tag's message: the note
    is its first line that is not a "wallet:" line, cut at TOOL_NOTE_MAX characters."""
    note, wallets = "", []
    for line in str(message or "").splitlines():
        match = WALLET_LINE_RE.match(line)
        if match:
            wallets.append((match.group(1).lower(), match.group(2), match.group(3)))
        elif not note and line.strip():
            note = line.strip()
    if len(note) > TOOL_NOTE_MAX:
        note = note[:TOOL_NOTE_MAX - 1].rstrip() + "…"
    return note, wallets


def load_tool_changes(repo=None, fetch: bool = True) -> list:
    """The annotated tags of `repo` (default: the checkout this script is in) as [{"tag", "date"
    (YYYY-MM-DD), "note", "wallets": [(key, version, from or None)]}], oldest first. Never
    raises. With `fetch`, first a best-effort `git fetch --tags` (5s connect, 15s overall, no
    prompts); a failure there is one line on stderr and the local tags are used."""
    repo = str(repo or REPO_ROOT)
    try:
        if fetch:
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0",
                   "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=5"}
            try:
                done = subprocess.run(["git", "-C", repo, "fetch", "--tags", "--quiet", "origin"],
                                      env=env, timeout=15, capture_output=True, text=True)
                if done.returncode:
                    print("tag fetch failed; using the tags already here", file=sys.stderr)
            except (OSError, subprocess.SubprocessError):
                print("tag fetch failed; using the tags already here", file=sys.stderr)
        done = subprocess.run(
            ["git", "-C", repo, "for-each-ref", "refs/tags", "--format="
             "%(refname:short)%1f%(objecttype)%1f%(taggerdate:short)%1f%(contents)%1e"],
            capture_output=True, text=True, timeout=15)
        if done.returncode:
            return []
        out = []
        for record in done.stdout.split("\x1e"):
            parts = record.strip("\n").split("\x1f", 3)
            if len(parts) < 4 or parts[1] != "tag" or not re.match(r"\d{4}-\d{2}-\d{2}$", parts[2]):
                continue
            note, wallets = parse_tag_message(parts[3])
            out.append({"tag": parts[0], "date": parts[2], "note": note or parts[0],
                        "wallets": wallets})
        return sorted(out, key=lambda e: (e["date"], e["tag"]))
    except Exception as exc:                      # the report must not fail for its changelog
        print(f"tool changelog skipped: {exc}", file=sys.stderr)
        return []


def _date_of(text: str):
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _fmt_date(d) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def prepare_tool_changes(changes: list, history: list, current_ts: str) -> dict:
    """The entries the page shows: {"wallet": [entry], "wide": [entry]} with each wallet entry
    {"n", "tag", "date", "note", "key", "wallet" (name), "version", "start" (date or None), "ts"
    (the first run on or after its date)}, numbered oldest first; "wide" is newest first. Kept:
    dated from the oldest recorded run's day to the current run's day. A wallet key the history
    does not know is skipped with a warning on stderr."""
    runs = sorted(((str(r.get("run_ts")), r) for r in history
                   if str(r.get("run_ts")) <= str(current_ts) and _run_dt(r.get("run_ts"))),
                  key=lambda t: t[0])
    if not runs or not changes:
        return {"wallet": [], "wide": []}
    first_day, last_day = _run_dt(runs[0][0]).date(), _run_dt(str(current_ts)).date()
    known = {key for _, r in runs for key in (r.get("wallets") or {})}
    wallet, wide = [], []
    for change in sorted(changes, key=lambda c: (c["date"], c["tag"])):
        day = _date_of(change["date"])
        if day is None or not first_day <= day <= last_day:
            continue
        ts = next((t for t, _ in runs if _run_dt(t).date() >= day), None)
        if not change["wallets"]:
            wide.append({"tag": change["tag"], "date": day, "note": change["note"], "ts": ts})
        for key, version, since in change["wallets"]:
            if key not in known:
                print(f'tool changelog: tag {change["tag"]} names unknown wallet "{key}"; '
                      'skipped', file=sys.stderr)
                continue
            start = _date_of(since) if since else None
            given = start is not None
            if since and not given:
                print(f'tool changelog: tag {change["tag"]}: bad "from" date "{since}" for '
                      f'{key}; using the first run with that version', file=sys.stderr)
            if start is None:
                start = next((_run_dt(t).date() for t, r in runs
                              if str(((r.get("wallets") or {}).get(key) or {})
                                     .get("version_name")) == version), None)
            wallet.append({"tag": change["tag"], "date": day, "note": change["note"], "key": key,
                           "wallet": display_name(key).replace("\u2011", "-"), "version": version, "start": start,
                           "given": given, "ts": ts})
    for n, entry in enumerate(wallet, 1):
        entry["n"] = n
    return {"wallet": wallet, "wide": wide[::-1]}


def _slot_days(slot: tuple) -> tuple:
    kind, item = slot
    return ((item["dt"].date(),) * 2 if kind == "run"
            else (item[0]["dt"].date(), item[-1]["dt"].date()))


def tool_pos(slots: list, day) -> float:
    """Where a day sits on the slot axis, in % of its width: the centre of the break slot whose
    runs span it (first run day < day <= last run day), else the left edge of the first slot whose
    first run is on or after it, else the right edge."""
    n = len(slots)
    for i, slot in enumerate(slots):
        first, last = _slot_days(slot)
        if slot[0] == "break" and first < day <= last:
            return (i + .5) / n * 100
    for i, slot in enumerate(slots):
        if _slot_days(slot)[0] >= day:
            return i / n * 100
    return 100.0


def notes_strip(slots: list, entries: list) -> tuple:
    """(svg html, numbers drawn): the marks of testing-tool updates under the All panel (spec
    2.3a). One lane per overlapping entry, at most NOTE_LANES; an entry that fits in none, or whose
    date is before the first slot, is not drawn (it stays in the list)."""
    if not slots or not entries:
        return "", []
    first_day = _slot_days(slots[0])[0]
    ends, drawn_marks = [], []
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
        drawn_marks.append((e, lane, ps, pd))
    if not drawn_marks:
        return "", []
    parts = []
    for e, lane, ps, pd in drawn_marks:
        top = lane * NOTE_LANE
        date = _fmt_date(e["date"])
        if ps < pd:
            what = (f'affected from {_fmt_date(e["start"])}' if e.get("given")
                    else f'first run with it {_fmt_date(e["start"])}')
            title = (f'{e["n"]}. {e["wallet"]} {e["version"]}: {what}; testing tool updated on '
                     f'{date} ({e["tag"]}).')
        else:
            title = (f'{e["n"]}. Testing tool updated for {e["wallet"]} {e["version"]} on {date} '
                     f'({e["tag"]}).')
        line = (f'<line class="nl" x1="{ps:.2f}%" x2="{pd:.2f}%" y1="{top + 6}" y2="{top + 6}"/>'
                f'<line class="nh" x1="{ps:.2f}%" x2="{pd:.2f}%" y1="{top + 6}" y2="{top + 6}"/>'
                if ps < pd else f'<line class="nh" x1="{pd:.2f}%" x2="{pd:.2f}%" '
                                f'y1="{top + 6}" y2="{top + 6}"/>')
        end = pd > 90
        parts.append(
            f'<g><title>{html.escape(title)}</title>{line}'
            f'<line class="nt" x1="{pd:.2f}%" x2="{pd:.2f}%" y1="{top + 2}" y2="{top + 10}"/>'
            f'<text x="{pd:.2f}%" dx="{-3 if end else 3}" y="{top + 8}" '
            f'text-anchor="{"end" if end else "start"}">{e["n"]}</text></g>')
    height = NOTE_LANE * (max(lane for _, lane, _, _ in drawn_marks) + 1)
    svg = (f'<div class="tr-row tr-notes"><span></span><svg width="100%" height="{height}" '
           f'role="img" aria-label="Testing-tool updates">{"".join(parts)}</svg></div>')
    return svg, [e["n"] for e, _, _, _ in drawn_marks]


TOOL_INTRO = ("When a wallet update changes its screens, the testing tool must catch up before it "
              "can test the new version; until then that wallet's results can drop.")
TOOL_INTRO_STRIP = " Numbers match the lines under the All collections panel."


def render_tool_changelog(prep: dict) -> str:
    """The "Testing tool changelog" table (Detailed view): one row per entry, newest first, wallet
    and tool-wide entries mixed by date (wallet entries first on one day). "" with no entries.
    prep["drawn"] holds the numbers the strip under the chart draws."""
    wallet, wide = prep["wallet"], prep["wide"]
    if not wallet and not wide:
        return ""
    drawn = set(prep.get("drawn") or [])
    rows = sorted([(e["date"], 1, e["n"], e) for e in wallet]
                  + [(e["date"], 0, -i, e) for i, e in enumerate(reversed(wide))],
                  key=lambda t: t[:3], reverse=True)
    body = []
    for day, is_wallet, _, e in rows:
        if is_wallet:
            line = ""
            if e["start"] and e["start"] < day:
                line = (f'affected from {_fmt_date(e["start"])}' if e.get("given")
                        else f'first run with it {_fmt_date(e["start"])}')
            if e["n"] not in drawn:
                line += (" · " if line else "") + "not drawn under the chart"
            sub = f'<span class="tl-sub">{html.escape(line)}</span>' if line else ""
            who = (f'<span class="tl-name">{html.escape(e["wallet"])}</span> '
                   f'<span class="tl-ver mono">{html.escape(e["version"])}</span>{sub}')
            num = str(e["n"])
        else:
            who, num = '<span class="tl-all">All wallets</span>', ""
        body.append(f'<tr><td class="tl-n">{num}</td><td class="tl-date">{_fmt_date(day)}</td>'
                    f'<td class="tl-who">{who}</td>'
                    f'<td class="tl-note">{html.escape(e["note"])}</td></tr>')
    intro = TOOL_INTRO + (TOOL_INTRO_STRIP if drawn else "")
    head = ('<tr><th scope="col" class="tl-n"><span aria-hidden="true">#</span>'
            '<span class="sr-only">Number</span></th><th scope="col" class="tl-date">Updated</th>'
            '<th scope="col" class="tl-who">Wallet</th><th scope="col">Change</th></tr>')
    return ('<div class="hist-part detail-only"><h3>Testing tool changelog</h3>'
            f'<p class="tool-intro">{html.escape(intro)}</p>'
            f'<table class="tool-log"><thead>{head}</thead><tbody>{"".join(body)}</tbody>'
            '</table></div>')


def tool_lines(prep: dict) -> dict:
    """{run ts: [(entry number or None, line)]} for the Builds cell of the first run on or after
    each entry's date."""
    out = {}
    for e in prep["wallet"]:
        if e["ts"]:
            out.setdefault(e["ts"], []).append(
                f'Testing tool updated for {e["wallet"]} {e["version"]} ({e["n"]})')
    for e in prep["wide"]:
        if e["ts"]:
            out.setdefault(e["ts"], []).append("Testing tool updated")
    return out


def _glyph_sentence(shown: list) -> str:
    """One sentence per glyph the chart draws on its bottom line, or ""."""
    parts = []
    if any(r["gap"] and r["gap"][0] == "no result" and not r["outage"] for r in shown):
        parts.append("○ on the bottom line marks a run with no test case counted.")
    if any(r["gap"] and r["gap"][0] == "nothing passed" and not r["outage"] for r in shown):
        parts.append("× on the bottom line marks a run where nothing passed.")
    if any(r["outage"] for r in shown):
        parts.append("◇ marks a test-environment outage.")
    return " ".join(parts)


def render_bars(history: list, current_ts: str, groups: dict, type_of, detailed: bool,
                tool: Optional[dict] = None) -> str:
    """The count bars. Summary: the All panel, the last 7 days only, no breaks, and a one-line
    note when that week holds fewer than two runs. Detailed: All and one panel per collection,
    the week plus the earlier runs that changed a lot, with breaks and a "last 7 days" bracket."""
    runs = chart_runs(history, current_ts, groups, type_of)
    if len(runs) < 2:
        return ""
    sel = chart_selection(runs, week_only=not detailed)
    shown = sel["shown"]
    if len(shown) < 2 or not any(r["bar"] for r in shown):
        return "" if detailed else f'<p class="caption tr-none">{html.escape(NO_WEEK_NOTE)}</p>'
    slots = []
    for r in shown:
        if r["ts"] in sel["breaks"]:
            slots.append(("break", sel["breaks"][r["ts"]]))
        slots.append(("run", r))
    biggest = max(r["total"] for r in shown)
    step = bar_step(biggest)
    nice_all = -(-biggest // step) * step
    k = ALL_PLOT / nice_all
    current = next((r for r in runs if r["ts"] == current_ts), None)
    cur_all = current["all"] if current and current["bar"] else None
    tail = (f"This run: {_split_text(cur_all)}, {_plural(sum(cur_all))}." if cur_all else "")
    view = "d" if detailed else "s"
    names = [TREND_ALL]
    if detailed:
        order = list(dict.fromkeys(groups.values())) + [OTHER]
        names += [g for g in order if any(r["figs"]["colls"].get(g) for r in shown)]
    strip, marked = notes_strip(slots, (tool or {}).get("wallet") or []) if detailed else ("", [])
    if tool is not None and detailed:
        tool["drawn"] = marked
    panels = "".join(_bar_panel(name, slots, sel, current_ts, step, k, detailed, tail, view,
                                strip if name == TREND_ALL else "")
                     for name in names)
    years = sorted({r["dt"].year for r in shown})
    caption = CHART_CAPTION_DETAILED if detailed else CHART_CAPTION_SUMMARY
    if detailed:
        caption += " Runs of " + " and ".join(str(y) for y in years) + "."
        extra = _glyph_sentence(shown)
        caption += f" {extra}" if extra else ""
        caption += NOTES_CAPTION if marked else ""
    elif _glyph_sentence(shown):
        caption += " " + _glyph_sentence(shown)
    return (f'<figure class="trend" aria-describedby="trend-cap-{view}">'
            f'<p class="caption" id="trend-cap-{view}">{html.escape(caption)}</p>{panels}'
            '</figure>')


def _builds_changed(entry: dict, earlier: list, visible: set) -> list:
    """The wallets whose build differs from the most recent earlier run that has an entry for
    them: "Paradym 1.24.0", or "Hovi 1.3.0 (34)" when only the build number moved. `earlier` is
    the older entries, newest first; only wallets in `visible` (the ones the current report
    draws, by wallet key) are named."""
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
            label = f"{name} ({code})"
        else:
            label = str(name or code)
        out.append(f'{display_name(wallet)} {label}')
    return out


def render_run_table(history: list, current_ts: str, groups: dict, type_of,
                     tool: Optional[dict] = None) -> str:
    """"Run history": every recorded run up to the current one, newest first, with the chart's
    figures as text and what put the run in the chart. At most 899px wide each row is a card."""
    runs = chart_runs(history, current_ts, groups, type_of)
    if len(runs) < 2:
        return ""
    sel = chart_selection(runs)
    order = list(dict.fromkeys(groups.values())) + [OTHER]
    names = [g for g in order if any(r["figs"]["colls"].get(g) for r in runs)]
    head = ("<tr><th scope='col'>Run</th><th scope='col'>All collections</th>"
            + "".join(f"<th scope='col'>{html.escape(g)}</th>" for g in names)
            + "<th scope='col'>In the chart</th><th scope='col'>Builds</th>"
            "<th scope='col'>Dropped out · back · joined</th></tr>")
    tool_at = tool_lines(tool or {"wallet": [], "wide": []})
    cur_run = next((r for r in runs if r["ts"] == current_ts), None)
    visible = ({col.partition("-")[0] for col in ReportRun.of_entry(cur_run["entry"]).columns}
               if cur_run else None)
    rows = []
    for i in range(len(runs) - 1, -1, -1):
        run = runs[i]
        current = run["ts"] == current_ts
        now = '<span class="now">this run</span>' if current else ""
        figs = run["figs"]
        outage = (f'<span class="rh-out">outage: {figs["errors"]} of {figs["ran"]} ended in an '
                  'error</span>' if run["outage"] else "")

        def cell(label, val, extra=""):
            if not val or not sum(val):
                return f"<td class='none' data-label='{html.escape(label)}'>&mdash;</td>"
            sub = f"{val[1]} failed · {val[2]} no verdict" + extra
            return (f"<td data-label='{html.escape(label)}'>{stat(val[0], sum(val))}"
                    f"<span class='rh-sub'>{html.escape(sub)}</span></td>")

        if run["bar"]:
            unc = f" · {figs['uncounted']} not counted" if figs["uncounted"] else ""
            cells = [cell(TREND_ALL, run["all"], unc).replace("</td>", outage + "</td>")]
            cells += [cell(g, figs["colls"].get(g),
                           f" · {figs['uncounted_colls'][g]} not counted"
                           if figs["uncounted_colls"].get(g) else "") for g in names]
        else:
            text = (f'<span class="rh-out">outage: {figs["errors"]} of {figs["ran"]} ended in an '
                    'error</span>' if run["outage"] else html.escape(run_gap_text(run["gap"])))
            cells = [f"<td class='nil' data-label='{TREND_ALL}'>{text}</td>"]
            cells += [f"<td class='none' data-label='{html.escape(g)}'>&mdash;</td>" for g in names]
        if run["ts"] in sel["week"]:
            why = " · ".join(["last 7 days"] + (["; ".join(sel["trig"][run["ts"]])]
                                                 if run["ts"] in sel["trig"] else []))
        else:
            why = "; ".join(sel["why"].get(run["ts"], []))
        own = ReportRun.of_entry(run["entry"]).columns
        shown_runs = _builds_changed(
            run["entry"], [r["entry"] for r in reversed(runs[:i])],
            {col.partition("-")[0] for col in own} if visible is None else visible)
        tool_html = "".join(f'<span class="rh-tool">{html.escape(t)}</span>'
                            for t in tool_at.get(run["ts"], []))
        drop = run["drop"]
        drop_html = "".join(f'<span class="rh-drop-l">{label}: {html.escape(", ".join(names))}'
                            '</span>' for label, names in (("Dropped out", drop["out"]),
                                                           ("Back", drop["back"]),
                                                           ("Joined", drop["joined"])) if names)
        rows.append(
            f'<tr class="{"current" if current else ""}"><th scope="row" class="when">'
            f'{html.escape(_run_date(run["ts"]))}{now}</th>{"".join(cells)}'
            f'<td class="rh-why" data-label="In the chart">{html.escape(why)}</td>'
            f'<td class="rh-builds" data-label="Builds">{html.escape(", ".join(shown_runs))}'
            f'{tool_html}</td>'
            f'<td class="rh-drop" data-label="Dropped out · back · joined">{drop_html}</td>'
            '</tr>')
    return ('<div class="hist-part run-table"><h3>Run history</h3>'
            '<p class="caption">Every recorded run, newest first, counted as that run\'s matrix '
            'showed it: the same figures as the chart, with what put each run in it and which '
            'wallet builds changed.</p>'
            f'<div class="table-wrap"><table class="hist rh"><thead>{head}</thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div></div>')


def dropped_note(matrix: dict, history: list) -> str:
    """The overview's one line under the collection lines: what the current run dropped out of,
    against its comparison run (chart_runs' R'); "" when nothing did, or the run is an outage."""
    current = matrix["run_ts"]
    runs = chart_runs(history, current, matrix.get("agent_groups") or {},
                      matrix_type_keys(matrix))
    run = next((r for r in runs if r["ts"] == current), None)
    if not run or not run["ref"] or not run["drop"]["out"]:
        return ""
    return (f'Dropped out since the run of {_day(run["ref"]["ts"])} (passed nothing, so not '
            f'shown): {", ".join(run["drop"]["out"])}.')


def render_history(matrix: dict, layout: list, shown: set, history: list,
                   tool_changes: Optional[list] = None) -> str:
    current = matrix["run_ts"]
    groups = matrix.get("agent_groups") or {}
    type_of = matrix_type_keys(matrix)
    tool = prepare_tool_changes(tool_changes or [], history, current)
    summary = render_bars(history, current, groups, type_of, detailed=False)
    detailed = render_bars(history, current, groups, type_of, detailed=True, tool=tool)
    parts = []
    if summary:
        heading = "Test cases per run, last 7 days"
        parts.append(f'<div class="hist-part summary-only"><h3>{heading}</h3>{summary}</div>')
    if detailed:
        parts.append(f'<div class="hist-part detail-only"><h3>Test cases per run</h3>'
                     f'{detailed}</div>')
    updates = render_tool_changelog(tool)
    if updates:
        parts.append(updates)
    compared = matrix.get("compared_to")
    if compared:
        was = next((r for r in history if str(r.get("run_ts")) == str(compared)), None)
        after = ""
        if was:
            errors, ran = run_error_share(ReportRun.of_entry(was))
            if is_outage(errors, ran):
                after = " (that run was an outage)"
        parts.append(f'<div class="hist-part detail-only"><h3>Since the run of '
                     f'{html.escape(_day(compared))}{after}</h3>'
                     f'{_change_sentences(matrix, was)}{_moves(matrix, layout)}</div>')
    table = render_run_table(history, current, groups, type_of, tool)
    if table:
        parts.append(table.replace('class="hist-part run-table"',
                                   'class="hist-part run-table detail-only"', 1))
    if not any(parts):
        return ""
    return f'<section class="sec" id="history"><h2>History</h2>{"".join(parts)}</section>'


# ---------------------------------------------------------------------------
# About this report: generated blocks, then the authored ones
# ---------------------------------------------------------------------------

ABOUT_TESTS = ("Each test case pairs one wallet app with one issuer or verifier service and runs "
               "the whole issuance or verification flow on Android, with no human in the loop.")


def _left_out_text(matrix: dict, layout: list, with_history: bool = True) -> str:
    """The page's one statement of the hiding rule and of what the figures count, as HTML."""
    text = ("Wallets, issuers and verifiers that did not pass a single test case in the run are "
            "left out of the report: they are not shown, and their test cases count in no "
            "figure. Every figure on the page therefore counts only the test cases shown in the "
            "matrix. A test stopped by the testing side is shown in the matrix but counts in no "
            "figure.")
    if with_history:
        text += (" Earlier runs in the history are counted the same way, each with its own "
                 "left-out wallets, issuers and verifiers. The overview names those that dropped "
                 "out since the run before, and the detailed run history names them run by run.")
    return text


def render_about(matrix: dict, layout: list, info: Optional[dict], with_history: bool = True):
    """The reference blocks at the foot of the page, and the ids they carry for the link line.

    The two generated blocks open the left column. Authored blocks from report_info.json follow:
    a "column" of "left" or "right" puts one there, in file order; a block that names none
    alternates. A block with a "legend" (the old status key) is skipped: the key above the matrix
    replaces it. Each authored h3 gets its title's slug as id.
    """
    ids = {"about", "about-tests", "left-out"}
    columns = {
        "left": [f'<div class="info-block"><h3 id="about-tests">About these tests</h3>'
                 f'<p>{html.escape(ABOUT_TESTS)}</p></div>',
                 f'<div class="info-block"><h3 id="left-out">What is left out</h3>'
                 f'<p>{_left_out_text(matrix, layout, with_history)}</p></div>'],
        "right": [],
    }
    auto = 1  # the generated blocks are on the left, so the first unplaced block goes right
    for block in (info or {}).get("blocks", []):
        if block.get("legend"):
            continue
        title = str(block.get("title", ""))
        slug = slugify(title)
        id_attr = ""
        if slug and slug not in ids:
            ids.add(slug)
            id_attr = f' id="{slug}"'
        inner = [f'<h3{id_attr}>{html.escape(title)}</h3>']
        if block.get("body"):
            inner.append(_body_html(block["body"]))
        if block.get("links"):
            inner.append(_links_html(block["links"]))
        side = str(block.get("column", "")).strip().lower()
        if side not in columns:
            side = "left" if auto % 2 == 0 else "right"
            auto += 1
        columns[side].append(f'<div class="info-block">{"".join(inner)}</div>')
    cols = "".join(f'<div class="info-col">{"".join(columns[side])}</div>'
                   for side in ("left", "right") if columns[side])
    return (f'<section class="sec about" id="about"><h2>About this report</h2>'
            f'<div class="info">{cols}</div></section>', ids)


def render_html(matrix: dict, output_dir: Path, embed: bool,
                info: Optional[dict] = None, history: Optional[list] = None,
                tool_changes: Optional[list] = None) -> str:
    history = history or []
    layout = visible_layout(matrix)
    shown = shown_cells(layout)
    about, ids = render_about(matrix, layout, info, len(history) > 1)
    now = datetime.now()
    return PAGE.format(
        title=html.escape(f"Wallet interoperability · {_day(matrix['run_ts'])}"),
        css=TOKENS_CSS + CSS,
        header=render_header(matrix, ids),
        status=render_status(matrix, layout, dropped_note(matrix, history)),
        results=render_results(matrix, layout, shown, output_dir, embed, history),
        flowline=render_flow_line(matrix, shown),
        history=render_history(matrix, layout, shown, history, tool_changes),
        about=about,
        generated=f"{now.day} {now:%b %Y, %H:%M}",
        script=SCRIPT,
    )


# ---------------------------------------------------------------------------
# Registry, info file and history helpers
# ---------------------------------------------------------------------------


def load_agent_groups(registry: Path = REPO_ROOT / "config" / "providers.json") -> dict:
    """Map each matrix row ("hovi_issuer") to the group its provider belongs to in the registry.

    The group is provenance ("Pension demo", "FIDES Community"), so it is declared once, next to the
    provider in config/providers.json, rather than kept in a list here that would drift from it.
    Insertion order follows the registry, which is what fixes the order the groups render in.

    A missing or unreadable registry yields no groups, and the report renders ungrouped — split
    by Issuers and Verifiers alone: a report is still worth having without them.
    """
    try:
        data = json.loads(registry.read_text())
    except (OSError, ValueError):
        return {}
    groups = {}
    for section, suffix in (("issuers", "issuer"), ("verifiers", "verifier")):
        for name, entry in (data.get(section) or {}).items():
            if isinstance(entry, dict) and entry.get("group"):
                groups[f"{name}_{suffix}"] = entry["group"]
    return groups


def row_label(agent: str) -> str:
    """A matrix row's name without its role: "hovi_issuer" -> "Hovi".

    The row already sits under an Issuers or Verifiers heading, so repeating the role on every
    row only makes the names longer. Everywhere a name appears on its own — the history strip's
    "new agent" notes, tooltips — keeps the full `display_name`, since there nothing says which
    of the two a bare "Hovi" means.
    """
    return display_name(re.sub(r"_(issuer|verifier)$", "", agent))


def load_report_info(path: Path) -> Optional[dict]:
    """Read the explanatory blocks from a report_info.json file.

    Returns None when the file is absent — the report still renders, just
    without the info cards — but says so on stderr, since a silently missing
    status key on a published page is easy to overlook. Malformed JSON is a
    mistake rather than a choice, so it aborts.
    """
    if not path.exists():
        hint = ""
        template = path.parent / INFO_TEMPLATE
        if template.exists():
            hint = f" (copy {template.name} to {path.name} to add them)"
        print(f"note: no {path.name} in {path.parent}; "
              f"rendering without info section{hint}", file=sys.stderr)
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        sys.exit(f"Invalid JSON in {path}: {exc}")


def _body_html(body) -> str:
    """Join a block body into one paragraph.

    Accepts a string, or a list of strings joined with single spaces so long
    prose can be line-wrapped in the JSON. Inserted as raw HTML so inline tags
    in the source text keep working.
    """
    if isinstance(body, (list, tuple)):
        text = " ".join(str(part) for part in body)
    else:
        text = str(body)
    return f"<p>{text}</p>"


def _links_html(links) -> str:
    parts = []
    for link in links:
        href = str(link.get("href", ""))
        label = str(link.get("label", ""))
        if not href.startswith(SAFE_LINK_SCHEMES):
            print(f"note: skipping link with unsupported href {href!r}", file=sys.stderr)
            continue
        glyph = LINK_ICONS.get(link.get("icon", ""), "")
        parts.append(
            f'<a class="repo-link" href="{html.escape(href, quote=True)}"'
            ' target="_blank" rel="noopener">'
            f'{glyph}<span>{html.escape(label)}</span></a>'
        )
    if not parts:
        return ""
    return f'<div class="repo-links">{"".join(parts)}</div>'


def _coverage(entry: dict):
    """The column keys and agent names a recorded run covered."""
    columns, agents = set(), set()
    for rows in (entry.get("cells") or {}).values():
        for col, ags in rows.items():
            columns.add(col)
            agents.update(ags)
    return columns, agents


def _column_name(key: str) -> str:
    """Readable name for a stored column key ("gataca-jwk" -> "Gataca (jwk)").

    Wallet directory names carry no hyphen, so the first segment is the
    wallet and anything after it is the parametrize variant.
    """
    wallet, _, variant = key.partition("-")
    return column_label(wallet, variant or None)


def _version_changes(entry: dict, earlier: Optional[dict]) -> list:
    """Wallets whose build differs from the run before it.

    This is what makes the history worth keeping rather than a row of tallies:
    a column that turned red between two runs usually turned red because
    something shipped.
    """
    if not earlier:
        return []
    notes = []
    before = earlier.get("wallets") or {}
    for wallet, info in sorted((entry.get("wallets") or {}).items()):
        was = before.get(wallet)
        if not was:
            continue
        was_code, code = str(was.get("version_code")), str(info.get("version_code"))
        if was_code == code:
            continue
        was_name, name = was.get("version_name"), info.get("version_name")
        if was_name and name and was_name != name:
            change = f'{was_name} \u2192 {name}'
        elif name:
            # Same marketing version, new build — hovi shipped 29 -> 34 as
            # 1.3.0 both times. Showing "1.3.0 -> 1.3.0" would read as a bug.
            change = f'{name} ({was_code} \u2192 {code})'
        else:
            change = f'build {was_code} \u2192 {code}'
        notes.append(f'{display_name(wallet)} {change}')
    return notes


def run_highlights(entry: dict, earlier: Optional[dict]) -> list:
    """Why this run earns a row in the strip, as (kind, text) pairs.

    A run that matched the one before it on every count says nothing a reader
    needs; listing it only makes the rows that do matter harder to find. Four
    things qualify: the number of passing cells moved, the run covered ground
    the previous one did not, it stopped covering ground the previous one did,
    or a wallet shipped a new build.
    """
    if not earlier:
        return []
    out = []

    passed = (entry.get("totals") or {}).get("Passed", 0)
    was_passed = (earlier.get("totals") or {}).get("Passed", 0)
    if passed != was_passed:
        delta = passed - was_passed
        kind = "up" if delta > 0 else "down"
        arrow = "\u2191" if delta > 0 else "\u2193"
        word = "more" if delta > 0 else "fewer"
        out.append((kind, f"{arrow}{abs(delta)}",
                    f"{abs(delta)} {word} cell{'s' if abs(delta) != 1 else ''} "
                    f"passing than the previous recorded run."))

    columns, agents = _coverage(entry)
    was_columns, was_agents = _coverage(earlier)
    for key in sorted(columns - was_columns):
        out.append(("cover", f"new wallet: {_column_name(key)}", ""))
    for agent in sorted(agents - was_agents):
        out.append(("cover", f"new agent: {display_name(agent)}", ""))
    # Coverage lost matters as much as coverage gained, and is easier to miss:
    # a wallet that stops being tested leaves no red cell behind, it simply
    # stops having cells. Without this the passing count can fall and nothing
    # on the page says the matrix got smaller.
    for key in sorted(was_columns - columns):
        out.append(("drop", f"dropped wallet: {_column_name(key)}", ""))
    for agent in sorted(was_agents - agents):
        out.append(("drop", f"dropped agent: {display_name(agent)}", ""))

    for note in _version_changes(entry, earlier):
        out.append(("version", note, ""))
    return out


def run_figures(entry: dict, groups: dict, type_of=None) -> dict:
    """What one recorded run's report counted, under that run's own hiding (in_report):
      all, colls   (passed, failed, no verdict) over the run and per collection (registry order,
                   Other last; only collections with a counted test case). "No verdict" is
                   Inconclusive, Blocked and Not delivered together.
      uncounted    drawn test cases stopped by the testing side (uncounted_colls: per collection)
      ran_colls    the collections with any counted test case, before hiding
      errors, ran  Error cells and test cases counted before any hiding: the outage test
      skipped      the stored count of skipped test cases
    A past run is grouped by today's registry: that lets a run from before groups existed be
    read in the same collections, and a provider no longer in it falls under "Other". An entry
    with no cells (recorded before cells were kept) has stored totals only: no collection split."""
    totals = entry.get("totals") or {}
    skipped = totals.get("Skipped") or 0
    if not entry.get("cells"):
        passed, failed, error = (totals.get(k, 0) for k in ("Passed", "Failed", "Error"))
        return {"all": (passed, failed, error), "colls": {}, "uncounted": 0, "errors": error,
                "ran": failed + error, "skipped": skipped, "uncounted_colls": {},
                "ran_colls": set()}
    run = ReportRun.of_entry(entry, type_of)
    allc, colls, uncounted, unc_colls = [0, 0, 0], {}, 0, {}
    ran_colls = {groups.get(agent, OTHER) for (flow, col, agent), (o, r) in run.cells.items()
                 if o in COUNTED_OUTCOMES and counted(o, r)}
    for (flow, col, agent), (outcome, reason) in run.cells.items():
        if not drawn(run, flow, agent, col):
            continue
        if outcome in COUNTED_OUTCOMES and not counted(outcome, reason):
            uncounted += 1
            coll = groups.get(agent, OTHER)
            unc_colls[coll] = unc_colls.get(coll, 0) + 1
            continue
        if not in_report(run, flow, agent, col):
            continue
        i = {"pass": 0, "fail": 1}.get(run.state(flow, col, agent), 2)
        allc[i] += 1
        colls.setdefault(groups.get(agent, OTHER), [0, 0, 0])[i] += 1
    order = list(dict.fromkeys(groups.values())) + [OTHER]
    errors, ran = run_error_share(run)
    return {"all": tuple(allc), "colls": {g: tuple(colls[g]) for g in order if g in colls},
            "uncounted": uncounted, "errors": errors, "ran": ran, "skipped": skipped,
            "uncounted_colls": unc_colls, "ran_colls": ran_colls}


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def entity_labels(entry: dict, groups: dict) -> dict:
    """{(kind, id): name} for every wallet column and every issuer / verifier agent an entry has
    cells for. kind is "wallet", "issuer" or "verifier"; a wallet column reads as its matrix
    header ("Gataca (jwk)"), an agent as "{row label} issuer" ("Walt.id verifier"), with its
    collection's tag added when the same name occurs in two collections."""
    out, seen = {}, {}
    for flow, section in (entry.get("cells") or {}).items():
        role = "issuer" if flow == "issuance" else "verifier"
        for col, agents in (section or {}).items():
            out[("wallet", col)] = _cap(_column_name(col))
            for agent in agents:
                coll = groups.get(agent, OTHER)
                name = f"{_cap(row_label(agent))} {role}"
                out[(role, agent)] = name
                seen.setdefault(name, set()).add(coll)
    for (role, agent), name in list(out.items()):
        if role != "wallet" and len(seen[name]) > 1:
            coll = groups.get(agent, OTHER)
            out[(role, agent)] = f"{name} ({COLLECTION_TAGS.get(coll, coll)})"
    # Outside the matrix the non-breaking hyphen of "SD-JWT" is a plain one.
    return {key: name.replace("\u2011", "-") for key, name in out.items()}


def run_entities(entry: dict, groups: dict, type_of=None) -> dict:
    """What one recorded run drew and ran, by entity (see entity_labels): {"drawn": set, "ran":
    set, "names": {entity: name}}. Drawn: the wallet column or the (agent) row passed something;
    ran: it has a counted test case (pass, fail or error, not stopped by the testing side)."""
    run = ReportRun.of_entry(entry, type_of)
    ran = set()
    for (flow, col, agent), (o, r) in run.cells.items():
        if o in COUNTED_OUTCOMES and counted(o, r):
            role = "issuer" if flow == "issuance" else "verifier"
            ran.update({("wallet", col), (role, agent)})
    drawn_set = {("wallet", col) for col in run.columns}
    drawn_set |= {("issuer" if flow == "issuance" else "verifier", agent)
                  for flow, agent in run.rows}
    return {"drawn": drawn_set & ran, "ran": ran, "names": entity_labels(entry, groups)}


def dropouts(now: dict, before: dict) -> dict:
    """What dropped out of, and came back into, a run's matrix against the run before it
    (run_entities of each): {"out": [names], "back": [names]}, wallets first, then issuers, then
    verifiers, alphabetical. Dropped out: drawn before, tested now, drawn nowhere in this run.
    Back: tested before without being drawn, drawn now. Joined (wallet columns only): drawn now,
    with no counted cell in the run before. An entity not tested in one of the two
    runs is neither (the test set changed, which the other triggers cover)."""
    order = {"wallet": 0, "issuer": 1, "verifier": 2}
    names = {**before["names"], **now["names"]}

    def ordered(keys):
        return sorted(keys, key=lambda k: (order[k[0]], names[k].lower()))
    out = ordered({e for e in before["drawn"] if e in now["ran"] and e not in now["drawn"]})
    back = ordered({e for e in now["drawn"] if e in before["ran"] and e not in before["drawn"]})
    joined = ordered({e for e in now["drawn"] if e[0] == "wallet" and e not in before["ran"]})
    return {"out": [names[k] for k in out], "back": [names[k] for k in back],
            "joined": [names[k] for k in joined],
            "out_wallets": [names[k] for k in out if k[0] == "wallet"],
            "back_wallets": [names[k] for k in back if k[0] == "wallet"],
            "joined_wallets": [names[k] for k in joined]}


def run_tally(entry: dict, type_of=None) -> tuple:
    """(passed, counted) for one recorded run, as its own matrix showed it: in_report() under
    that run's hiding, so the run's figure is the sum of its collections. An entry with no cells
    (recorded before cells were kept) falls back to its stored totals."""
    passed, failed, none = run_figures(entry, {}, type_of)["all"]
    return passed, passed + failed + none


def run_gap(entry: dict, type_of=None) -> Optional[tuple]:
    """Why a recorded run has no figure, or None when it has one: ("no result", skipped) when it
    counted no test case at all, ("nothing passed", n) when it counted n test cases but passed
    none, so its matrix left every wallet out."""
    figs = run_figures(entry, {}, type_of)
    if sum(figs["all"]):
        return None
    if figs["ran"]:
        return ("nothing passed", figs["ran"])
    return ("no result", figs["skipped"])


def run_gap_text(gap: tuple) -> str:
    """The short phrase a table shows in place of a figure."""
    kind, n = gap
    if kind == "nothing passed":
        return f"nothing passed ({n} test case{'s' if n != 1 else ''} ran)"
    return f"no test case counted ({n} skipped)" if n else "no test case counted"


def collection_tallies(entry: dict, groups: dict, type_of=None) -> dict:
    """Passed and counted test cases per collection for one recorded run, as {collection:
    (passed, total)}, under that run's own hiding (run_figures). Collections come back in
    registry order; one with no counted cell in this run is absent rather than zero, so a reader
    can tell "not shown" from "all failed"."""
    return {g: (p, p + f + n) for g, (p, f, n)
            in run_figures(entry, groups, type_of)["colls"].items()}



def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_dir", help="Path to a reports/<timestamp> directory")
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT),
                    help="Output directory (default: <repo>/status/)")
    ap.add_argument("--embed-icons", action="store_true",
                    help="Inline icons as base64 data URIs for a single-file HTML")
    ap.add_argument("--info", default=None,
                    help="Explanatory blocks JSON (default: <output>/.report_info.json)")
    ap.add_argument("--no-info", action="store_true",
                    help="Render the matrix alone, without the explanatory blocks")
    ap.add_argument("--history", default=None,
                    help=f"Run history JSON (default: <output>/{HISTORY_FILENAME})")
    ap.add_argument("--no-tag-fetch", action="store_true",
                    help="Read the testing-tool changelog from the tags already in the "
                         "checkout, without fetching them first")
    ap.add_argument("--tags-repo", default=None, metavar="DIR",
                    help="Repository whose annotated tags give the testing-tool changelog "
                         "(default: the checkout this script is in)")
    ap.add_argument("--no-history", action="store_true",
                    help="Do not read or record run history for this report")
    ap.add_argument("--backfill", action="store_true",
                    help="Scan for past runs and record every one of them in the "
                         "history before rendering (default scan: the run's own "
                         "reports/ directory)")
    ap.add_argument("--scan", action="append", metavar="DIR",
                    help="Directory of run dirs to scan with --backfill. Repeatable; "
                         "overrides the default")
    ap.add_argument("--min-cells", type=int, default=DEFAULT_MIN_CELLS, metavar="N",
                    help=f"With --backfill, skip runs charting fewer than N cells "
                         f"(default {DEFAULT_MIN_CELLS}); keeps partial and "
                         f"single-wallet runs out of the history")
    args = ap.parse_args(argv)

    run_dir = resolve_run_dir(args.run_dir)
    output_dir = Path(args.output)
    if not output_dir.is_absolute():
        output_dir = (Path.cwd() / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    # Resolved after output_dir: the info file ships with the published site,
    # so it follows --output the same way icons/ does.
    info_path = Path(args.info) if args.info else output_dir / INFO_FILENAME
    info = None if args.no_info else load_report_info(info_path)
    matrix = collect(run_dir)

    # History follows --output for the same reason the info file does. It is
    # read before rendering (the page marks what changed) and written after
    # (this run joins the record).
    history_path = Path(args.history) if args.history else output_dir / HISTORY_FILENAME
    history = [] if args.no_history else load_history(history_path)

    if args.backfill:
        if args.no_history:
            sys.exit("--backfill and --no-history contradict each other")
        roots = [Path(d) for d in args.scan] if args.scan else [run_dir.parent]
        kept, skipped = discover_runs(roots, args.min_cells)
        history = backfill_history(history, kept)
        print(f"backfilled {len(kept)} run{'s' if len(kept) != 1 else ''} from "
              f"{', '.join(str(r) for r in roots)}")
        if skipped:
            print(f"  skipped {len(skipped)} charting fewer than "
                  f"{args.min_cells} cells: "
                  + ", ".join(f"{n} ({c})" for n, _p, _m, c in skipped[:6])
                  + (" ..." if len(skipped) > 6 else ""))

    # Backfill first, so the page compares against the run that really came
    # before it rather than against whatever happened to be recorded already.
    annotate_changes(matrix, previous_run(history, matrix["run_ts"]))
    if not args.no_history:
        history = update_history(history, history_entry(matrix))

    tool_changes = load_tool_changes(args.tags_repo, fetch=not args.no_tag_fetch)
    page = render_html(matrix, output_dir, args.embed_icons, info, history, tool_changes)
    (output_dir / "index.html").write_text(page, encoding="utf-8")
    (output_dir / "data.json").write_text(json.dumps(matrix, indent=2), encoding="utf-8")
    print(f"wrote {output_dir / 'index.html'}")
    print(f"wrote {output_dir / 'data.json'}")
    if not args.no_history:
        write_history(history_path, history)
        print(f"wrote {history_path} ({len(history)} run"
              f"{'s' if len(history) != 1 else ''} kept)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
