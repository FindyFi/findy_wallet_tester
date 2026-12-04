from appium.webdriver.common.appiumby import AppiumBy

from base.base_page import BasePage
from base.utils import wait_present

# unime's "Connection Request" screen. It comes before every credential offer, even from an issuer
# unime has connected to before, and before a verifier's information request. It shows
# "Connection Request", the counterparty's name and domain, a trust label ("Unverified Domain" or
# "Untrusted Domain"), sometimes an "Identity not verified" card, "New connection", "Only accept
# new connections that you recognize and trust", then the buttons "Accept connection" and
# "Reject". It waits for a tap, so a flow that does not answer it stalls here and reads as
# `processing`. The title and the accept button are the same in every variant, so they are the
# anchors.
SCREEN_ID = (AppiumBy.XPATH, '//*[@text="Connection Request"]')

_ACCEPT = (AppiumBy.XPATH, '//*[@text="Accept connection"]')


def on_screen(driver, timeout: float = 2) -> bool:
    return wait_present(driver, SCREEN_ID, timeout=timeout)


class ConnectionRequestPage(BasePage):
    def accept(self):
        self.click(_ACCEPT, timeout=2)
