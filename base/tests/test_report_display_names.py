"""Row and column labels the compact report publishes.

`display_name` turns a key such as "animo_pid_mdoc_issuer" into the label a reader sees. The
labels are published, so they are asserted as exact strings. The keys themselves (and with them
the run history) never change; only the text shown does.
"""
import json
from pathlib import Path

import pytest

from generate_compact_report import display_name

REGISTRY = Path(__file__).resolve().parents[2] / "config" / "providers.json"


@pytest.mark.parametrize("key,label", [
    ("animo_pid_mdoc_issuer", "Animo PID mDoc Issuer"),
    ("animo_pid_sdjwt_issuer", "Animo PID SD-JWT Issuer"),
    ("multipaz_mdl_issuer", "Multipaz mDL Issuer"),
    ("igrant_playground_pid_sdjwt_verifier", "iGrant Playground PID SD-JWT Verifier"),
    ("findynet_ips_issuer", "Findynet IPS Issuer"),
    ("animo_av_mdoc_issuer", "Animo AV mDoc Issuer"),
    ("opintotodiste_openbadge_sdjwt_issuer", "Opintotodiste Open Badge SD-JWT Issuer"),
    # Spellings that were already there, and plain title-casing, stay as they were.
    ("waltid_issuer", "walt.id Issuer"),
    ("eudiplo_pid_mdoc_verifier", "EUDIPLO PID mDoc Verifier"),
    ("eudi_reference_mdl_verifier", "EUDI Reference mDL Verifier"),
    ("talao_lpid_issuer", "Talao LPID Issuer"),
    ("hovi_issuer", "Hovi Issuer"),
    ("heidi", "Heidi"),
])
def test_a_key_is_shown_with_its_published_label(key, label):
    assert display_name(key) == label


# Title-cased forms of abbreviations and brands that have a spelling of their own. Seeing one in a
# label means a registry entry introduced a token DISPLAY_OVERRIDES does not know yet.
_MISSPELLED = {"Mdoc", "Sdjwt", "Mdl", "Ips", "Av", "Pid", "Lpid", "Igrant", "Openbadge", "Waltid",
               "Eudi", "Eudiplo"}


def _registry_rows():
    registry = json.loads(REGISTRY.read_text())
    return [f"{name}_{section[:-1]}" for section in ("issuers", "verifiers")
            for name in registry.get(section, {})]


@pytest.mark.parametrize("row", _registry_rows())
def test_no_registry_row_is_shown_with_a_title_cased_abbreviation(row):
    assert not set(display_name(row).split()) & _MISSPELLED, display_name(row)
