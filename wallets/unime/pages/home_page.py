from appium.webdriver.common.appiumby import AppiumBy
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException

from base.base_page import BasePage
from base.credential_count import CredentialCountUnavailable
from base.utils import wait_present

# Home screen is identified by the bottom navigation bar tabs that are always present.
# The greeting text ("What's up, Me.", "How are you, Me.", etc.) changes — do not use it.
SCREEN_ID = (AppiumBy.XPATH, '//*[@text="Scan"]')

# Home with credentials (unime 0.21.0): a "My data" heading, then one Button per credential card,
# siblings in one container. A card's label starts with its logo's image id ("img_…") only when the
# issuer has a logo (Talao's has none), so a card is found by its place after the heading, not by
# its label. The "Add" button, the bottom bar and the result sheet unime shows over home each sit
# in a container of their own, so none of their Buttons is a sibling of the heading.
# Home with no credentials shows "It's a bit quiet in here" in place of the heading. The heading
# with no card after it is the list still drawing, not an empty wallet.
_CARDS = '//*[@text="My data"]/following-sibling::android.widget.Button'
_FIRST_CARD = (AppiumBy.XPATH, f"({_CARDS})[1]")
_EMPTY = (AppiumBy.XPATH, '//*[@text="It\'s a bit quiet in here"]')

# Right after an unlock, home and its bottom bar are up before the card list has drawn, and a read
# then finds no cards in a wallet that holds some. So a count is believed only when the cards or the
# empty state are on screen and two reads this far apart agree.
_SETTLE_S = 1.0


def on_screen(driver, timeout: float = 2) -> bool:
    return wait_present(driver, SCREEN_ID, timeout=timeout)


class HomePage(BasePage):
    def wait_until_loaded(self):
        try:
            WebDriverWait(self.driver, self._get_timeout("default")).until(
                EC.presence_of_element_located(SCREEN_ID)
            )
        except TimeoutException:
            raise RuntimeError("UniMe home screen did not load within timeout")

    def _read(self):
        """Cards on home: their number, 0 for the empty state, None while neither has drawn."""
        if self.driver.find_elements(*_EMPTY):
            return 0
        return len(self.driver.find_elements(AppiumBy.XPATH, _CARDS)) or None

    def _settled_count(self) -> int:
        """The number of cards once two reads `_SETTLE_S` apart agree.

        Raises TimeoutException when that does not happen within the default timeout.
        """
        previous = [None]                             # no read has drawn anything yet

        def settled(_driver):
            n = self._read()
            agreed = n is not None and n == previous[0]
            previous[0] = n
            return (n,) if agreed else False          # a tuple, so that 0 counts as an answer

        return WebDriverWait(self.driver, self._get_timeout("default"),
                             poll_frequency=_SETTLE_S).until(settled)[0]

    def open_credential(self) -> bool:
        """Open the first credential card. False when the wallet presents none.

        Deleting returns to home with the next card first, so "open the first, delete, repeat" is
        a complete traversal — no indexing into a list that shifts underneath us.

        The card is looked up again on every call, never kept: the list recomposes after a delete,
        and a held reference goes stale.
        """
        try:
            if self._settled_count() == 0:
                return False
        except TimeoutException:
            return False
        self.click(_FIRST_CARD)
        return True

    def count_credentials(self) -> int:
        """Return the number of credential cards in the wallet.

        Home has to be showing for zero to mean anything, and the card list (or the empty state)
        has to have drawn and stopped changing; otherwise the count is unavailable, not 0.
        """
        if not on_screen(self.driver, timeout=self._get_timeout("default")):
            raise CredentialCountUnavailable(
                "unime: home screen is not showing, so a count would mean 'could not look', "
                "not 'wallet is empty'"
            )
        timeout = self._get_timeout("default")
        try:
            return self._settled_count()
        except TimeoutException:
            raise CredentialCountUnavailable(
                "unime: home showed neither its credential list nor its empty state, or the list "
                f"kept changing, for {timeout:g}s"
            )
        except WebDriverException as e:
            raise CredentialCountUnavailable(f"unime: credential card lookup failed: {e.msg or type(e).__name__}") from e
