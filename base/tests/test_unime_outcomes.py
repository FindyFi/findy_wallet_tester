"""unime's error surface and its Connection Request screen, against its own captured screens.

Two layers, neither touching a device:

- the **page probes** run for real against screens copied from unime's own XML dumps, through a
  driver that evaluates the page modules' XPath with ElementTree;
- the **flows** run for real against a `Phone` whose screen changes when something is tapped.

unime renders its refusals as a toast over the home screen, so the cases that matter are the ones
where home is in the tree at the same moment: a check that looks at home first publishes them as
`dismissed`.
"""
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import replace
from types import SimpleNamespace

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import NoSuchElementException, StaleElementReferenceException

import generate_compact_report as report
from base import deeplink, interstitials, outcome, progress
from wallets.unime.flows import _failures as failures
from wallets.unime.flows import credential_flow as cf, verification_flow as vf
from wallets.unime.pages import (
    connection_request_page, credential_offer_page, error_page, home_page, pin_page,
    result_sheet, verification_request_page, verification_review_page)
from wallets.unime.screens import SCREENS

PACKAGE = "com.impierce.identity_wallet"

# unime's own words, from the dumps.
HEADING = "Couldn't open this request"
HOVI_CAUSE = ("UniMe got an answer from core-agent.hovi.id that it couldn't understand. Contact "
              "them if this keeps happening.")
QR_CAUSE = ("This QR code isn't a request UniMe can handle. Scan a QR code for receiving or "
            "sharing credentials.")
OLD_HEADING = "Oops!"
OLD_MESSAGE = "Something went wrong. Please try again."


def _tv(text):
    return f'<android.widget.TextView text="{text}" package="{PACKAGE}"/>'


def _screen(*texts, extra=""):
    inner = "".join(_tv(t) for t in texts)
    return (f'<hierarchy><android.webkit.WebView package="{PACKAGE}">'
            f'<android.view.View>{inner}{extra}</android.view.View>'
            f'<android.widget.TextView text="untitled page" resource-id="svelte-announcer"/>'
            f'</android.webkit.WebView></hierarchy>')


# Home is still in the tree under the toast, as in the dumps.
HOME_TEXTS = ("ME", "Welcome back, Me.", "Scan", "Activity")
HOME = _screen(*HOME_TEXTS)
TOAST_HOVI = _screen(*HOME_TEXTS, HEADING, HOVI_CAUSE)
TOAST_QR = _screen(*HOME_TEXTS, HEADING, QR_CAUSE)
OLD_ERROR = _screen(*HOME_TEXTS, OLD_HEADING, OLD_MESSAGE)
CONNECTION = _screen("Connection Request", "https://procivis.staging.findy.fi",
                     "Unverified Domain", "New connection", "Accept connection", "Reject")
# The same screen before a credential offer, as hovi's issuer gets it. Other issuers show
# "Untrusted Domain" and no "Identity not verified" card; the title and the buttons are the same.
ISSUER_CONNECTION = _screen(
    "Connection Request", "Kela", "core-agent.hovi.id", "Unverified Domain",
    "Identity not verified",
    "UniMe can’t find this issuer’s DID document. Its credential is checked, and the connection "
    "is linked to the DID that signed it.",
    "New connection", "Only accept new connections that you recognize and trust",
    "Accept connection", "Reject")
VERIFIER = "https://procivis.staging.findy.fi"


def _button(text):
    return f'<android.widget.Button text="{text}" package="{PACKAGE}"/>'


# unime 0.21.0's information request, then the review it leads to; the verifier's name is in the
# review's share button.
SHARE_DATA = _screen(
    "Share Data", f"{VERIFIER} wants to see", "procivis.staging.findy.fi", "Unverified Domain",
    "3 of 3 requested fields shared",
    extra=_button("Review and share") + _button("Decline"))
REVIEW = _screen(
    "Review", f"You are sharing with {VERIFIER}", "procivis.staging.findy.fi",
    "Unverified Domain", "Will be shared · 3 fields",
    "Kela Pension Credential · omakela.pensiondemo.findy.fi",
    extra=_button(f"Share with {VERIFIER}") + _button("Decline"))
OFFER = _screen("Credential Offer", "Accept credentials", "Reject")


def _sheet(title, *lines, buttons=("Close",)):
    """unime's result sheet over home, laid out as in its dumps: two decorative Views, the title,
    then every line and button as the title's siblings, with an icon after the first line."""
    body, rest = lines[0], lines[1:]
    tv = "".join(_tv(t) for t in rest)
    bt = "".join(f'<android.widget.Button text="{b}" package="{PACKAGE}"/>' for b in buttons)
    return _screen(*HOME_TEXTS, extra=(
        f'<android.app.AlertDialog package="{PACKAGE}">'
        f'<android.view.View><android.widget.Button text="" package="{PACKAGE}"/></android.view.View>'
        f'<android.view.View>{_tv("")}<android.widget.Image package="{PACKAGE}"/></android.view.View>'
        f'<android.widget.TextView text="{title}" resource-id="interaction-result-title" '
        f'package="{PACKAGE}"/>{_tv(body)}<android.widget.Image package="{PACKAGE}"/>{tv}{bt}'
        f'</android.app.AlertDialog>'))


# The sheet's copy, as unime 0.21.0 words each refusal and the success.
DPOP_SHEET = _sheet(
    "Kela didn't issue this",
    "Kela couldn't accept the request. Try again, or contact them if this keeps happening.",
    "Request sent to Kela", "Refused by Kela", "Error code", "invalid_dpop_proof",
    "Missing required DPoP proof", "HTTP 400", buttons=("Close", "Copy error details"))
DPOP_SAID = ("Kela didn't issue this. Error code: invalid_dpop_proof, Missing required DPoP "
             "proof, HTTP 400. Kela couldn't accept the request. Try again, or contact them if "
             "this keeps happening. Request sent to Kela; Refused by Kela.")
UNTRUSTED_SHEET = _sheet(
    "Couldn't add the credential",
    "UniMe couldn't verify who Kela is, so it stopped to keep your data safe.",
    "Couldn't send request to Kela", "Issued by Kela", "Error code", "untrusted", "No response")
UNTRUSTED_SAID = ("Couldn't add the credential. Error code: untrusted, No response. UniMe "
                  "couldn't verify who Kela is, so it stopped to keep your data safe. Couldn't "
                  "send request to Kela; Issued by Kela.")
UNPARSED_SHEET = _sheet(
    "Couldn't add the credential",
    "UniMe got an answer from EUDI Wallet dev that it couldn't understand. Contact them if this "
    "keeps happening.",
    "Couldn't send request to EUDI Wallet dev", "Issued by EUDI Wallet dev", "Error code",
    "invalid_response", "No response")
UNPARSED_SAID = ("Couldn't add the credential. Error code: invalid_response, No response. UniMe "
                 "got an answer from EUDI Wallet dev that it couldn't understand. Contact them if "
                 "this keeps happening. Couldn't send request to EUDI Wallet dev; Issued by EUDI "
                 "Wallet dev.")
DONE_SHEET = _sheet(
    "All done!", "Your new credential from Talao issuer is in your wallet.",
    "Request sent to Talao issuer", "Issued by Talao issuer", "Closing automatically in 5 s",
    buttons=("Done",))
# unime's working sheet. Only its title is known; it gives way within seconds.
WORKING_SHEET = _sheet("Requesting from Kela", "Kela", buttons=())


class _Node:
    def __init__(self, phone, node):
        self._phone, self._node = phone, node

    def get_attribute(self, name):
        return self._node.get(name, "")

    def is_displayed(self):
        return True

    def is_enabled(self):
        return True

    def click(self):
        self._phone.tap(self._node.get("text", ""))


class Screen:
    """One screen as a driver. Understands exactly the XPath shapes unime's pages use — a text or
    resource-id equality, starts-with, a union of those, and a step to the next or to every
    following TextView sibling — and fails on any other, so a locator written in a shape this
    cannot read fails here, not by matching nothing."""
    current_package = PACKAGE
    capabilities: dict = {}

    def __init__(self, xml):
        self.xml = xml
        self.tapped = []
        self.then = {}
        self._load(xml)

    def _load(self, xml):
        self.root = ET.fromstring(xml)
        self.parent = {c: p for p in self.root.iter() for c in p}

    def tap(self, label):
        self.tapped.append(label)
        if label in self.then:
            self._load(self.then[label])

    def _one(self, expr):
        m = re.fullmatch(r'//\*\[(@(text|resource-id)="([^"]*)"|starts-with\(@text,"([^"]*)"\))\]'
                         r'(/following-sibling::android\.widget\.TextView(\[1\])?)?', expr)
        assert m, f"unsupported XPath: {expr}"
        attr, exact, prefix = m.group(2), m.group(3), m.group(4)
        hits = [n for n in self.root.iter()
                if (n.get(attr) == exact if exact is not None
                    else n.get("text", "").startswith(prefix))]
        if not m.group(5):
            return hits
        out = []
        for n in hits:
            sibs = list(self.parent[n])
            after = [s for s in sibs[sibs.index(n) + 1:] if s.tag == "android.widget.TextView"]
            out.extend(after[:1] if m.group(6) else after)
        return out

    def find_elements(self, by, value):
        assert by == AppiumBy.XPATH
        found = []
        for expr in value.split(" | "):
            found.extend(self._one(expr))
        return [_Node(self, n) for n in found]

    def find_element(self, by, value):
        found = self.find_elements(by, value)
        if not found:
            raise NoSuchElementException(value)
        return found[0]


def _fast_wait_present(driver, locator, timeout=2):
    return bool(driver.find_elements(*locator))


@pytest.fixture(autouse=True)
def fast_probes(monkeypatch):
    """`wait_present` polls on the real clock; a fake screen answers at once instead. Waits that
    use WebDriverWait directly run on a virtual clock, so a timeout costs no real time."""
    for module in (error_page, connection_request_page, credential_offer_page, home_page,
                   pin_page, verification_request_page, verification_review_page):
        monkeypatch.setattr(module, "wait_present", _fast_wait_present)
    monkeypatch.setattr(outcome, "detect_crash_or_anr", lambda *a, **k: None)
    monkeypatch.setattr(interstitials, "handle_permission_if_present", lambda *a, **k: False)
    monkeypatch.setattr(deeplink, "fire", lambda *a, **k: None)
    clock = [0.0]                                     # WebDriverWait reads monotonic + sleep
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    progress.reset()
    yield
    progress.reset()


# --- the page probe, against the captured copy ---------------------------------------------------

@pytest.mark.parametrize("xml, said", [
    (TOAST_HOVI, f"{HEADING}: {HOVI_CAUSE}"),
    (TOAST_QR, f"{HEADING}: {QR_CAUSE}"),
    (OLD_ERROR, OLD_MESSAGE),
], ids=["issuer-response", "not-a-request", "old-copy"])
def test_the_error_probe_matches_each_copy_and_reads_what_unime_said(xml, said):
    screen = Screen(xml)
    assert error_page.present(screen)
    assert error_page.message(screen) == said


@pytest.mark.parametrize("xml", [
    HOME, CONNECTION, SHARE_DATA, REVIEW, OFFER,
    _screen(*HOME_TEXTS, OLD_HEADING),                 # "Oops!" alone is not the screen
    _screen(*HOME_TEXTS, OLD_MESSAGE),                 # nor is the generic sentence alone
], ids=["home", "connection-request", "share-data", "review", "offer", "old-heading-only",
        "old-message-only"])
def test_the_error_probe_stays_quiet_on_every_other_screen(xml):
    screen = Screen(xml)
    assert not error_page.present(screen)
    assert error_page.message(screen) == ""


def test_a_heading_with_no_cause_line_is_still_the_error_and_quotes_the_heading():
    screen = Screen(_screen(*HOME_TEXTS, HEADING))
    assert error_page.present(screen)
    assert error_page.message(screen) == HEADING


def test_the_cause_is_the_line_after_the_heading_not_any_line_of_the_screen():
    screen = Screen(_screen(HEADING, HOVI_CAUSE, "Scan", "Activity"))
    assert error_page.message(screen) == f"{HEADING}: {HOVI_CAUSE}"


def test_only_the_current_copy_is_kept_from_retrying():
    assert error_page.keeps_no_retry(f"{HEADING}: {HOVI_CAUSE}")
    assert error_page.keeps_no_retry(HEADING)
    assert not error_page.keeps_no_retry(OLD_MESSAGE)
    assert not error_page.keeps_no_retry("")


def test_unime_wires_both_error_hooks_to_the_page():
    assert SCREENS.probe("error") is error_page.present
    assert SCREENS.error_text is error_page.message


# --- the result sheet, against the captured copy -------------------------------------------------

@pytest.mark.parametrize("xml, said", [
    (DPOP_SHEET, DPOP_SAID), (UNTRUSTED_SHEET, UNTRUSTED_SAID), (UNPARSED_SHEET, UNPARSED_SAID),
], ids=["issuer-refused", "untrusted", "unparsed-answer"])
def test_a_refusal_sheet_is_a_refusal_and_is_quoted_line_by_line(xml, said):
    screen = Screen(xml)
    assert result_sheet.verdict(screen) == result_sheet.REFUSED
    assert result_sheet.message(screen) == said


def test_the_all_done_sheet_is_stored():
    assert result_sheet.verdict(Screen(DONE_SHEET)) == result_sheet.STORED


@pytest.mark.parametrize("xml", [WORKING_SHEET, HOME, OFFER, TOAST_HOVI],
                         ids=["working", "home", "offer", "toast"])
def test_no_verdict_while_unime_is_working_or_shows_no_sheet(xml):
    assert result_sheet.verdict(Screen(xml)) == ""


def test_the_report_cell_shows_each_refusals_error_code():
    """The report cuts a cell's text at 200 characters, and the flow's own sentence takes the
    first ~70. The code has to come before that cut."""
    for xml, code in ((DPOP_SHEET, "invalid_dpop_proof, Missing required DPoP proof, HTTP 400"),
                      (UNTRUSTED_SHEET, "untrusted, No response"),
                      (UNPARSED_SHEET, "invalid_response, No response")):
        headline = ("FlowFailure: [rejected] [credential_flow] unime accepted the offer for "
                    f"'credential_issuance' and then failed: \"{result_sheet.message(Screen(xml))}\"")
        assert code in report._detail(headline)


def test_a_new_refusal_title_still_reads_as_a_refusal():
    screen = Screen(_sheet("Something else went wrong", "Try again.", "Error code", "x"))
    assert result_sheet.verdict(screen) == result_sheet.REFUSED
    assert result_sheet.code(screen) == "x"
    assert result_sheet.message(screen) == "Something else went wrong. Error code: x. Try again."


def test_an_unknown_title_without_an_error_code_is_waited_out_not_refused():
    assert result_sheet.verdict(Screen(_sheet("Enter the code", "Kela sent you a code."))) == ""


def test_a_title_that_ends_its_own_sentence_gets_no_second_full_stop():
    screen = Screen(_sheet("Oops!", "Try again.", "Error code", "x"))
    assert result_sheet.message(screen) == "Oops! Error code: x. Try again."


# --- the flows -----------------------------------------------------------------------------------

PAGE_ARGS = {"timeouts": {"default": 2, "credential_offer": 1.5}}


def _no_grace(monkeypatch):
    """Skip the home grace for the cases that are not about it, so a verdict costs no 5 seconds."""
    quick = replace(SCREENS, home_grace=0.0)
    monkeypatch.setattr(cf, "SCREENS", quick)
    monkeypatch.setattr(vf, "SCREENS", quick)


def _issue(screen):
    cf.run(screen, provider=SimpleNamespace(get=lambda n: "openid-credential-offer://x"),
           credential_name="credential_issuance", app_package=PACKAGE, **PAGE_ARGS)


def _verify(screen):
    vf.run(screen, provider=SimpleNamespace(get=lambda n: "openid4vp://x"),
           credential_name="pension_verification", app_package=PACKAGE, **PAGE_ARGS)


def _raised(fn, screen):
    with pytest.raises(outcome.FlowFailure) as exc:
        fn(screen)
    return exc.value


@pytest.mark.parametrize("xml, cause", [(TOAST_HOVI, HOVI_CAUSE), (TOAST_QR, QR_CAUSE)],
                         ids=["issuer-response", "not-a-request"])
@pytest.mark.parametrize("flow, run, what, expected", [
    ("credential_flow", _issue, "credential_issuance", "credential offer"),
    ("verification_flow", _verify, "pension_verification", "information request"),
])
def test_the_new_copy_is_rejected_and_quotes_unime_exactly(monkeypatch, xml, cause, flow, run,
                                                           what, expected):
    _no_grace(monkeypatch)
    err = _raised(run, Screen(xml))
    assert err.category == outcome.REJECTED
    assert str(err) == (f"[rejected] [{flow}] unime rejected '{what}': \"{HEADING}: {cause}\". "
                        f"It could not process the {expected} [no_retry]")


def test_the_old_copy_is_still_rejected_and_may_be_retried(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_issue, Screen(OLD_ERROR))
    assert err.category == outcome.REJECTED
    assert str(err) == ("[rejected] [credential_flow] unime rejected 'credential_issuance': "
                        f"\"{OLD_MESSAGE}\". It could not process the credential offer")


def test_a_bare_home_screen_is_still_dismissed(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_issue, Screen(HOME))
    assert err.category == outcome.DISMISSED


def test_a_toast_that_arrives_just_after_home_is_still_the_refusal():
    """Insurance for the 5s home grace. A bare home after delivery is a cold start where unime
    dropped the link (no UserError in logcat), so `dismissed` is right for it; a refusal is
    normally logged 0.6-1.5s after delivery. A slower toast is not known to happen, but costs
    nothing to allow for."""
    screen = Screen(HOME)
    start = time.time()

    class Late(Screen):
        def find_elements(self, by, value):
            if time.time() - start > 0.6 and self.xml is HOME:
                self.xml = TOAST_QR
                self._load(TOAST_QR)
            return super().find_elements(by, value)
    err = _raised(_verify, Late(HOME))
    assert err.category == outcome.REJECTED
    assert QR_CAUSE in str(err)


def test_the_connection_request_is_accepted_and_the_flow_goes_on_to_share(monkeypatch):
    _no_grace(monkeypatch)
    screen = Screen(CONNECTION)
    screen.then = {"Accept connection": SHARE_DATA, "Review and share": REVIEW,
                   f"Share with {VERIFIER}": ALL_DONE}
    _verify(screen)
    assert screen.tapped == ["Accept connection", "Review and share", f"Share with {VERIFIER}"]
    assert progress.snapshot()["steps"] == [
        "start: answered connection-request (1)",
        "present: unime showed the screen it was waited for",
        "open: unime showed the screen it was waited for",
        "match: unime offered its review of the data to share",
        "accept: unime shared for 'pension_verification' and said \"All done!\"",
    ]


def test_a_connection_request_that_comes_back_is_not_accepted_forever(monkeypatch):
    _no_grace(monkeypatch)
    screen = Screen(CONNECTION)                       # tapping changes nothing
    err = _raised(_verify, screen)
    assert screen.tapped == ["Accept connection"] * 2
    assert err.category == outcome.PROMPT_LOOP
    assert str(err) == (
        "[prompt_loop] [verification_flow] unime kept re-showing connection-request for "
        "'pension_verification' instead of progressing to an information request. Every prompt "
        "was answered and a fresh one appeared immediately")


def test_the_connection_request_is_never_rejected_by_the_flow(monkeypatch):
    _no_grace(monkeypatch)
    screen = Screen(CONNECTION)
    screen.then = {"Accept connection": SHARE_DATA, "Review and share": REVIEW,
                   f"Share with {VERIFIER}": ALL_DONE}
    _verify(screen)
    assert "Reject" not in screen.tapped and "Decline" not in screen.tapped


def test_the_issuers_connection_request_is_accepted_and_the_flow_goes_on_to_the_offer(monkeypatch):
    _no_grace(monkeypatch)
    screen = Screen(ISSUER_CONNECTION)
    screen.then = {"Accept connection": OFFER, "Accept credentials": HOME}
    _issue(screen)
    assert screen.tapped == ["Accept connection", "Accept credentials"]
    assert progress.snapshot()["steps"] == [
        "start: answered connection-request (1)",
        "present: unime showed the screen it was waited for",
        "present: unime accepted the offer for 'credential_issuance', no error within 2s",
    ]


def test_an_issuers_connection_request_that_comes_back_is_not_accepted_forever(monkeypatch):
    _no_grace(monkeypatch)
    screen = Screen(ISSUER_CONNECTION)                # tapping changes nothing
    err = _raised(_issue, screen)
    assert screen.tapped == ["Accept connection"] * 2
    assert err.category == outcome.PROMPT_LOOP
    assert str(err) == (
        "[prompt_loop] [credential_flow] unime kept re-showing connection-request for "
        "'credential_issuance' instead of progressing to a credential offer. Every prompt was "
        "answered and a fresh one appeared immediately")


# --- after the accept: the result sheet ----------------------------------------------------------

def _offer_then(*after):
    """An offer whose accept brings up `after`: one screen, or a list of (from_second, xml)."""
    screen = Timed(OFFER, *(after if isinstance(after[0], tuple) else [(0, after[0])]))
    screen.then = {"Accept credentials": None}
    return screen


class Timed(Screen):
    """A screen that, once `trigger` is tapped, follows a timeline on the virtual clock:
    [(seconds after the tap, xml), ...]. Other taps act as on a `Screen`."""
    def __init__(self, xml, *timeline, trigger="Accept credentials"):
        super().__init__(xml)
        self.timeline, self.tapped_at, self.trigger = timeline, None, trigger

    def tap(self, label):
        if label != self.trigger:
            return super().tap(label)
        self.tapped.append(label)
        self.tapped_at = time.monotonic()

    def find_elements(self, by, value):
        if self.tapped_at is not None:
            now = [x for t, x in self.timeline if time.monotonic() - self.tapped_at >= t]
            if now and now[-1] is not self.xml:
                self.xml = now[-1]
                self._load(self.xml)
        return super().find_elements(by, value)


@pytest.mark.parametrize("xml, said", [
    (DPOP_SHEET, DPOP_SAID), (UNTRUSTED_SHEET, UNTRUSTED_SAID), (UNPARSED_SHEET, UNPARSED_SAID),
], ids=["issuer-refused", "untrusted", "unparsed-answer"])
def test_a_refusal_on_the_result_sheet_is_rejected_with_the_whole_sheet_quoted(
        monkeypatch, xml, said):
    _no_grace(monkeypatch)
    err = _raised(_issue, _offer_then(xml))
    assert err.category == outcome.REJECTED
    assert str(err) == ("[rejected] [credential_flow] unime accepted the offer for "
                        f"'credential_issuance' and then failed: \"{said}\". The step completed "
                        "but the wallet rejected the result [no_retry]")


def test_the_flow_waits_out_the_working_sheet_for_the_refusal(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_issue, _offer_then((0, WORKING_SHEET), (1, DPOP_SHEET)))
    assert DPOP_SAID in str(err)


def test_a_refusal_sheet_that_comes_up_after_home_is_still_read(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_issue, _offer_then((0, HOME), (1.4, UNTRUSTED_SHEET)))
    assert err.category == outcome.REJECTED
    assert UNTRUSTED_SAID in str(err)


def test_all_done_completes_the_accept_stage(monkeypatch):
    _no_grace(monkeypatch)
    _issue(_offer_then((0, WORKING_SHEET), (1, DONE_SHEET)))
    assert progress.snapshot()["steps"] == [
        "present: unime showed the screen it was waited for",
        "accept: unime accepted the offer for 'credential_issuance' and said \"All done!\"",
    ]


def test_with_no_sheet_the_flow_leaves_the_verdict_to_the_count(monkeypatch):
    _no_grace(monkeypatch)
    _issue(_offer_then(HOME))
    assert progress.snapshot()["steps"] == [
        "present: unime showed the screen it was waited for",
        "present: unime accepted the offer for 'credential_issuance', no error within 2s",
    ]


def test_a_sheet_that_stays_working_is_not_a_refusal(monkeypatch):
    _no_grace(monkeypatch)
    _issue(_offer_then(WORKING_SHEET))
    assert progress.snapshot()["steps"][-1] == (
        "present: unime accepted the offer for 'credential_issuance', no error within 2s")


def test_a_toast_after_the_accept_is_still_rejected_with_its_own_words(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_issue, _offer_then(TOAST_HOVI))
    assert str(err) == ("[rejected] [credential_flow] unime accepted the offer for "
                        f"'credential_issuance' and then failed: \"{HEADING}: {HOVI_CAUSE}\". The "
                        "step completed but the wallet rejected the result")


def test_a_toast_after_the_accept_is_answered_without_waiting_for_a_sheet(monkeypatch):
    _no_grace(monkeypatch)
    screen = _offer_then(TOAST_HOVI)
    with pytest.raises(outcome.FlowFailure):
        _issue(screen)
    assert time.monotonic() - screen.tapped_at < 0.5


def test_the_flow_waits_the_whole_offer_timeout_for_the_sheet(monkeypatch):
    _no_grace(monkeypatch)
    screen = _offer_then((0, HOME), (8, DPOP_SHEET))
    with pytest.raises(outcome.FlowFailure) as exc:
        cf.run(screen, provider=SimpleNamespace(get=lambda n: "openid-credential-offer://x"),
               credential_name="credential_issuance", app_package=PACKAGE,
               timeouts={"default": 2, "credential_offer": 10})
    assert DPOP_SAID in str(exc.value)


def test_an_unknown_error_code_is_rejected_but_may_be_retried(monkeypatch):
    _no_grace(monkeypatch)
    sheet = _sheet("Couldn't add the credential", "Something new.", "Error code", "new_code")
    err = _raised(_issue, _offer_then(sheet))
    assert str(err) == ("[rejected] [credential_flow] unime accepted the offer for "
                        "'credential_issuance' and then failed: \"Couldn't add the credential. "
                        "Error code: new_code. Something new.\". The step completed but the wallet "
                        "rejected the result")


def test_a_sheet_gone_before_it_is_read_publishes_no_empty_quote():
    ctx = SimpleNamespace(flow="credential_flow", what="credential_issuance")
    with pytest.raises(outcome.FlowFailure) as exc:
        failures.raise_refused_result(Screen(HOME), SCREENS, ctx, action="accepted the offer for")
    assert str(exc.value) == ("[rejected] [credential_flow] unime accepted the offer for "
                              "'credential_issuance' and then failed. The step completed but the "
                              "wallet rejected the result")


class _Gone:
    """An element unime redrew between finding it and reading it."""
    def get_attribute(self, name):
        raise StaleElementReferenceException("gone")


def test_a_title_that_goes_stale_mid_read_is_read_again(monkeypatch):
    _no_grace(monkeypatch)

    class Stale(Timed):
        stale = 1

        def find_elements(self, by, value):
            found = super().find_elements(by, value)
            if self.tapped_at is not None and "interaction-result-title" in value and self.stale:
                self.stale -= 1
                return [_Gone()]
            return found

    _issue(Stale(OFFER, (0, DONE_SHEET)))
    assert progress.snapshot()["steps"][-1] == (
        "accept: unime accepted the offer for 'credential_issuance' and said \"All done!\"")


# --- verification: Share Data -> Review -> result sheet ------------------------------------------

def _all_done(verifier=VERIFIER):
    return _sheet("All done!", f"{verifier} accepted your data.", f"Sent to {verifier}",
                  f"Approved by {verifier}", "Closing automatically in 5 s", buttons=("Done",))


ALL_DONE = _all_done()


def _shared(*, verifier=VERIFIER, review=None, then=None):
    """A phone that is on Share Data, reviews, shares, and ends on `then` (default: all done)."""
    screen = Screen(SHARE_DATA)
    screen.then = {"Review and share": review or REVIEW.replace(VERIFIER, verifier),
                   f"Share with {verifier}": then or _all_done(verifier)}
    return screen


@pytest.mark.parametrize("verifier", [VERIFIER, "verifier.example"])
def test_the_share_data_screen_is_reviewed_shared_and_read_from_the_result_sheet(monkeypatch,
                                                                                 verifier):
    _no_grace(monkeypatch)
    screen = _shared(verifier=verifier)
    _verify(screen)
    assert screen.tapped == ["Review and share", f"Share with {verifier}"]
    assert progress.snapshot()["steps"] == [
        "present: unime showed the screen it was waited for",
        "open: unime showed the screen it was waited for",
        "match: unime offered its review of the data to share",
        "accept: unime shared for 'pension_verification' and said \"All done!\"",
    ]


def test_a_refusal_sheet_after_the_share_is_rejected_and_quoted(monkeypatch):
    _no_grace(monkeypatch)
    # unime's sheet for a refused presentation is not known yet; the issuance refusal stands in for it.
    err = _raised(_verify, _shared(then=UNTRUSTED_SHEET))
    assert err.category == outcome.REJECTED
    # The codes unime's refusals keep from retrying are the same for a presentation as for an offer.
    assert str(err) == (
        "[rejected] [verification_flow] unime shared for 'pension_verification' and then failed: "
        f"\"{UNTRUSTED_SAID}\". The step completed but the wallet rejected the result [no_retry]")


def test_a_toast_after_the_share_is_rejected_with_its_own_words(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_verify, _shared(then=TOAST_HOVI))
    assert str(err) == ("[rejected] [verification_flow] unime shared for "
                        f"'pension_verification' and then failed: \"{HEADING}: {HOVI_CAUSE}\". "
                        "The step completed but the wallet rejected the result")


def test_a_review_that_never_comes_is_not_shared(monkeypatch):
    _no_grace(monkeypatch)
    screen = _shared(review=SHARE_DATA)                # tapping "Review and share" changes nothing
    err = _raised(_verify, screen)
    assert screen.tapped == ["Review and share"]
    assert err.category == outcome.PROCESSING
    assert str(err) == (
        "[processing] [verification_flow] unime was in front when the 2s wait for "
        "'pension_verification' ran out, but showed no review of the data to share, no error and "
        "no home screen that this framework recognises. The URL used the openid4vp:// scheme; "
        "whether unime registers it could not be read from the device. No "
        "processing/no_match/success screen is mapped for unime, so one may have been showing "
        "unrecognised.")


def test_a_toast_that_has_faded_by_the_time_it_is_probed_is_not_a_pass(monkeypatch):
    _no_grace(monkeypatch)
    monkeypatch.setattr(vf, "_after_share", lambda driver, timeout: vf._TOAST)
    err = _raised(_verify, _shared(then=HOME))
    assert err.category == outcome.PROCESSING
    assert str(err) == (
        "[processing] [verification_flow] unime shared for 'pension_verification' but showed "
        "neither its result sheet nor an error within 2s. Whether the presentation reached the "
        "verifier is unknown")


def _share_then(*after):
    """Share Data, then Review, then `after` (a list of (from_second, xml)) once shared."""
    screen = Timed(SHARE_DATA, *after, trigger=f"Share with {VERIFIER}")
    screen.then = {"Review and share": REVIEW}
    return screen


def test_a_toast_after_the_share_is_answered_without_waiting_for_a_sheet(monkeypatch):
    _no_grace(monkeypatch)
    screen = _share_then((0, TOAST_HOVI))
    with pytest.raises(outcome.FlowFailure):
        _verify(screen)
    assert time.monotonic() - screen.tapped_at < 0.5


def test_a_result_sheet_that_comes_up_after_home_is_still_read(monkeypatch):
    _no_grace(monkeypatch)
    # Calls vf.run directly: it needs a longer credential_offer timeout than _verify gives.
    vf.run(_share_then((0, HOME), (3, ALL_DONE)),
           provider=SimpleNamespace(get=lambda n: "openid4vp://x"),
           credential_name="pension_verification", app_package=PACKAGE,
           timeouts={"default": 2, "credential_offer": 10})
    assert progress.snapshot()["steps"][-1] == (
        "accept: unime shared for 'pension_verification' and said \"All done!\"")


def test_a_share_that_ends_on_bare_home_is_not_a_pass(monkeypatch):
    _no_grace(monkeypatch)
    err = _raised(_verify, _shared(then=HOME))
    assert err.category == outcome.PROCESSING
    assert str(err) == (
        "[processing] [verification_flow] unime shared for 'pension_verification' but showed "
        "neither its result sheet nor an error within 2s. Whether the presentation reached the "
        "verifier is unknown")
