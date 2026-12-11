"""unime's result sheet: what it says once an offer is accepted or a presentation is shared.

After the accept, or after the share on the review screen, unime raises a sheet over home. Its
title carries resource-id "interaction-result-title", the one resource-id unime exposes on these
screens, so the sheet is found by it and its verdict read from the title's copy (unime 0.21.0):

    "Requesting from <issuer>"        still working
    "All done!"                       stored, or accepted by the verifier; the sheet closes itself
                                      after a few seconds
    "Couldn't add the credential"     unime refused the issuer (error code untrusted,
                                      invalid_response)
    "<Issuer> didn't issue this"      the issuer refused unime (error code invalid_dpop_proof)

A refusal is told apart by its "Error code" line, which every refusal has and the success sheet
does not, so a new refusal wording still reads as one, and an unknown title without that line
(another step unime may show under the same id) is waited out instead.

Under the title a refusal shows, as sibling lines: what unime concluded, two steps ("Request sent
to Kela", "Refused by Kela"), then "Error code" followed by the code, a detail and, when the
counterparty answered, its HTTP status. The quote keeps every line, so a failure carries the code
and the counterparty's own reason.
"""
from appium.webdriver.common.appiumby import AppiumBy

_TITLE_ID = "interaction-result-title"
_TITLE = (AppiumBy.XPATH, f'//*[@resource-id="{_TITLE_ID}"]')
_LINES = (AppiumBy.XPATH,
          f'//*[@resource-id="{_TITLE_ID}"]/following-sibling::android.widget.TextView')
DONE = "All done!"
_WORKING = "Requesting from"
_ERROR_CODE = "Error code"

# Codes every attempt at the same offer or request gets again: they come from the counterparty's
# setup (an untrusted issuer or verifier, an answer unime cannot parse, a proof the issuer
# requires), so a rerun only repeats them. Any other code is retried.
KEEPS_NO_RETRY = frozenset({"untrusted", "invalid_response", "invalid_dpop_proof"})

STORED = "stored"
REFUSED = "refused"


def _clean(text) -> str:
    return " ".join((text or "").split())


def _title(driver) -> str:
    found = driver.find_elements(*_TITLE)
    return _clean(found[0].get_attribute("text")) if found else ""


def _lines(driver) -> list:
    """The sheet's lines under its title, in order, empty ones left out."""
    return [t for t in (_clean(e.get_attribute("text")) for e in driver.find_elements(*_LINES))
            if t]


def verdict(driver) -> str:
    """STORED or REFUSED when the sheet says so; "" while it is still working or not up."""
    title = _title(driver)
    if not title or title.startswith(_WORKING):
        return ""
    if title == DONE:
        return STORED
    return REFUSED if _ERROR_CODE in _lines(driver) else ""


def code(driver) -> str:
    """The refusal's error code ("invalid_dpop_proof"), or "" when the sheet shows none."""
    lines = _lines(driver)
    at = lines.index(_ERROR_CODE) + 1 if _ERROR_CODE in lines else len(lines)
    return lines[at] if at < len(lines) else ""


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else f"{text}."


def message(driver) -> str:
    """The sheet's lines as unime wrote them, or "" when no sheet is up.

    The title and the error code come first, then the explanation and the steps: the report's
    cell shows only the first ~130 characters of the quote, and the code is what tells one
    refusal from another. The whole sheet still reaches summary.json and app.log.

    "Kela didn't issue this. Error code: invalid_dpop_proof, Missing required DPoP proof, HTTP
    400. Kela couldn't accept the request. … Request sent to Kela; Refused by Kela."
    """
    title = _title(driver)
    if not title:
        return ""
    lines = _lines(driver)
    if _ERROR_CODE in lines:
        at = lines.index(_ERROR_CODE)
        lines, details = lines[:at], lines[at + 1:]
    else:
        details = []
    parts = [title]
    if details:
        parts.append(f"{_ERROR_CODE}: {', '.join(details)}")
    if lines:
        parts.append(lines[0])
    said = " ".join(_sentence(p) for p in parts)
    if lines[1:]:
        said += f" {'; '.join(lines[1:])}."
    return said
