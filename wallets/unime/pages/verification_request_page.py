from appium.webdriver.common.appiumby import AppiumBy

from base.base_page import BasePage
from base.utils import wait_present

# unime's information request, shown after the connection request (unime 1.0.0). It lists what the
# verifier wants to see; sharing is a second step on the review screen it leads to.
SCREEN_ID = (AppiumBy.XPATH, '//*[@text="Share Data"]')

_REVIEW = (AppiumBy.XPATH, '//*[@text="Review and share"]')
_DECLINE = (AppiumBy.XPATH, '//*[@text="Decline"]')


def on_screen(driver, timeout: float = 2) -> bool:
    return wait_present(driver, SCREEN_ID, timeout=timeout)


class VerificationRequestPage(BasePage):
    def review(self):
        t = self._get_timeout("credential_offer")
        self.find(_REVIEW, timeout=t).click()

    def decline(self):
        self.find(_DECLINE).click()
