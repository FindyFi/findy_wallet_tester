"""unime's credential count, and the card that cleanup opens, against home screens laid out as
unime 0.21.0 draws them.

Home with credentials: a "My data" heading, then one Button per credential, siblings in one
container. "Add", the bottom bar ("Me", "Scan", "Activity") and the result sheet unime shows over
home each sit in a container of their own. A card's label starts with its logo's image id ("img_…")
only when the issuer has a logo; Talao's has none. Home with no credentials shows "It's a bit quiet
in here" in place of the heading. Right after an unlock, home and its bottom bar are up before
either of those has drawn. The screens below copy that layout from unime's own XML dumps.

The phone runs on a virtual clock: `time.monotonic` and `time.sleep` are its own, so a screen that
changes after a few seconds costs no real time.
"""
import re
import time
import xml.etree.ElementTree as ET

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import NoSuchElementException, WebDriverException

from base.credential_count import CredentialCountUnavailable
from wallets.unime.pages.home_page import HomePage

PACKAGE = "com.impierce.identity_wallet"
KELA_1 = ("img_15201e7e-bde8-4f66-98ef-d1c586756200 Kela Pension Credential "
          "omakela.pensiondemo.findy.fi")
KELA_2 = ("img_e7967c2f-0871-4ae9-9274-6526df3a4eea Kela Pension Credential "
          "omakela.pensiondemo.findy.fi")
TALAO = "Personal ID Talao issuer"


def _node(tag, text=""):
    return f'<android.{tag} text="{text}" package="{PACKAGE}"/>'


def _view(*children):
    return f'<android.view.View package="{PACKAGE}">{"".join(children)}</android.view.View>'


def _home(*body, sheet=""):
    """Home as unime draws it: a header, the greeting, an icon and `body` in one container; "Add"
    in its own; the bottom bar in another; then any sheet over them."""
    header = _view(_node("widget.Button", "ME"), _node("widget.Button"), _node("widget.Button"))
    content = _view(header, _node("widget.TextView", "Hello, Me."), _node("widget.Image"), *body)
    bar = _view(*(_node("widget.Button", t) for t in ("Me", "Scan", "Activity")))
    portal = _view(_view(content, _view(_node("widget.Button", "Add"))), bar, sheet)
    return (f'<hierarchy><android.webkit.WebView package="{PACKAGE}">{_view(portal)}'
            f'</android.webkit.WebView></hierarchy>')


def _listed(*cards, sheet=""):
    return _home(_node("widget.TextView", "My data"),
                 *(_node("widget.Button", c) for c in cards), sheet=sheet)


EMPTY = _home(_node("widget.TextView", "It's a bit quiet in here"),
              _node("widget.TextView",
                    "Why not get some of your data verified to start your journey?"))
NOT_DRAWN = _home()                                   # home is up, its list is not yet
HEADING_ONLY = _home(_node("widget.TextView", "My data"))   # the heading is up, its cards are not
RESULT_SHEET = (f'<android.app.AlertDialog package="{PACKAGE}">'
                + _view(_node("widget.Button"))
                + _view(_node("widget.TextView"), _node("widget.Image"))
                + _node("widget.TextView", "Couldn&apos;t add the credential")
                + _node("widget.TextView", "Error code")
                + _node("widget.TextView", "untrusted")
                + _node("widget.Button", "Close")
                + '</android.app.AlertDialog>')
OFFER = (f'<hierarchy><android.webkit.WebView package="{PACKAGE}">'
         f'{_node("widget.TextView", "Credential Offer")}'
         f'{_node("widget.Button", "Accept credentials")}</android.webkit.WebView></hierarchy>')


class _Element:
    def __init__(self, phone, node):
        self._phone, self._node = phone, node

    def get_attribute(self, name):
        return self._node.get(name, "")

    def is_displayed(self):
        return True

    def is_enabled(self):
        return True

    def click(self):
        self._phone.tapped.append(self._node.get("text", ""))


class Phone:
    """A driver whose screen follows a timeline on a virtual clock.

    `timeline` is [(from_second, xml), ...]. Understands exactly the XPath shapes the home page
    uses — a text equality, optionally followed by `/following-sibling::android.widget.Button`, and
    the first match of that as `(…)[1]` — and fails on any other, so a locator this cannot read
    fails here instead of matching nothing.
    """
    current_package = PACKAGE

    def __init__(self, *timeline):
        self.timeline = timeline if isinstance(timeline[0], tuple) else ((0, timeline[0]),)
        self.now = 0.0
        self.tapped = []
        self.reads = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def _root(self):
        xml = [x for t, x in self.timeline if t <= self.now][-1]
        return ET.fromstring(xml)

    def find_elements(self, by, value):
        assert by == AppiumBy.XPATH
        self.reads += 1
        first = re.fullmatch(r'\((.*)\)\[1\]', value)
        if first:
            return self.find_elements(by, first.group(1))[:1]
        root = self._root()
        m = re.fullmatch(r'//\*\[@text="([^"]*)"\]'
                         r'(/following-sibling::android\.widget\.Button)?', value)
        assert m, f"unsupported XPath: {value}"
        parent = {c: p for p in root.iter() for c in p}
        hits = [n for n in root.iter() if n.get("text") == m.group(1)]
        if m.group(2):
            out = []
            for n in hits:
                sibs = list(parent[n])
                out.extend(s for s in sibs[sibs.index(n) + 1:] if s.tag == "android.widget.Button")
            hits = out
        return [_Element(self, n) for n in hits]

    def find_element(self, by, value):
        found = self.find_elements(by, value)
        if not found:
            raise NoSuchElementException(value)
        return found[0]


@pytest.fixture
def clock(monkeypatch):
    """Install a phone's clock as `time.monotonic` / `time.sleep` (selenium's waits use both)."""
    def install(phone):
        monkeypatch.setattr(time, "monotonic", phone.monotonic)
        monkeypatch.setattr(time, "sleep", phone.sleep)
        return phone
    return install


def _home_page(phone):
    return HomePage(phone, timeouts={"default": 10})


# --- what is a card ------------------------------------------------------------------------------

def test_a_card_without_a_logo_is_counted(clock):
    phone = clock(Phone(_listed(KELA_1, KELA_2, TALAO, TALAO, TALAO)))
    assert _home_page(phone).count_credentials() == 5


def test_only_logo_less_cards_are_still_counted(clock):
    phone = clock(Phone(_listed(TALAO, TALAO, TALAO)))
    assert _home_page(phone).count_credentials() == 3


def test_the_add_button_and_the_result_sheet_are_not_cards(clock):
    phone = clock(Phone(_listed(KELA_1, TALAO, sheet=RESULT_SHEET)))
    assert _home_page(phone).count_credentials() == 2


def test_an_empty_wallet_counts_zero(clock):
    phone = clock(Phone(EMPTY))
    assert _home_page(phone).count_credentials() == 0


# --- when to believe a count ---------------------------------------------------------------------

def test_the_count_waits_for_the_list_to_draw_after_an_unlock(clock):
    phone = clock(Phone((0, NOT_DRAWN), (2, _listed(KELA_1, KELA_2, TALAO))))
    assert _home_page(phone).count_credentials() == 3


def test_the_count_waits_for_the_list_to_stop_growing(clock):
    phone = clock(Phone((0, _listed(KELA_1)), (0.5, _listed(KELA_1, KELA_2, TALAO))))
    assert _home_page(phone).count_credentials() == 3


def test_the_heading_alone_is_the_list_still_drawing_not_an_empty_wallet(clock):
    phone = clock(Phone((0, HEADING_ONLY), (3, _listed(KELA_1, TALAO))))
    assert _home_page(phone).count_credentials() == 2


def test_a_home_that_never_draws_its_list_has_no_count(clock):
    phone = clock(Phone(NOT_DRAWN))
    with pytest.raises(CredentialCountUnavailable) as exc:
        _home_page(phone).count_credentials()
    assert str(exc.value) == ("unime: home showed neither its credential list nor its empty "
                              "state, or the list kept changing, for 10s")


def test_off_home_there_is_no_count(clock):
    phone = clock(Phone(OFFER))
    with pytest.raises(CredentialCountUnavailable) as exc:
        _home_page(phone).count_credentials()
    assert str(exc.value) == ("unime: home screen is not showing, so a count would mean "
                              "'could not look', not 'wallet is empty'")


class _LookupFails(Phone):
    """Home is up, but the card lookup itself errors (the session or the web view went away)."""
    def find_elements(self, by, value):
        if "following-sibling" in value:
            raise WebDriverException("web view is gone")
        return super().find_elements(by, value)


def test_a_failed_card_lookup_has_no_count(clock):
    phone = clock(_LookupFails(_listed(KELA_1)))
    with pytest.raises(CredentialCountUnavailable) as exc:
        _home_page(phone).count_credentials()
    assert str(exc.value) == "unime: credential card lookup failed: web view is gone"


# --- the card cleanup opens ----------------------------------------------------------------------

def test_cleanup_opens_a_card_without_a_logo(clock):
    phone = clock(Phone(_listed(TALAO, TALAO)))
    assert _home_page(phone).open_credential() is True
    assert phone.tapped == [TALAO]


def test_cleanup_opens_the_first_card_and_never_the_add_button(clock):
    phone = clock(Phone(_listed(KELA_1, TALAO)))
    assert _home_page(phone).open_credential() is True
    assert phone.tapped == [KELA_1]


def test_cleanup_finds_nothing_to_open_in_an_empty_wallet(clock):
    phone = clock(Phone(EMPTY))
    assert _home_page(phone).open_credential() is False
    assert phone.tapped == []


def test_cleanup_waits_for_the_list_before_deciding_there_is_nothing_to_open(clock):
    phone = clock(Phone((0, NOT_DRAWN), (2, _listed(TALAO))))
    assert _home_page(phone).open_credential() is True
    assert phone.tapped == [TALAO]
