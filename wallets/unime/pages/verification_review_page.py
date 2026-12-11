from appium.webdriver.common.appiumby import AppiumBy

from base.base_page import BasePage
from base.utils import wait_present

# The review unime shows after "Review and share" (unime 1.0.0): what will be shared, and the
# button that shares it. The verifier's name is part of that button's text, so it is found by its
# prefix.
SCREEN_ID = (AppiumBy.XPATH, '//*[@text="Review"]')

_SHARE = (AppiumBy.XPATH, '//*[starts-with(@text,"Share with ")]')
_DECLINE = (AppiumBy.XPATH, '//*[@text="Decline"]')


def on_screen(driver, timeout: float = 2) -> bool:
    return wait_present(driver, SCREEN_ID, timeout=timeout)


class VerificationReviewPage(BasePage):
    def share(self):
        t = self._get_timeout("credential_offer")
        self.find(_SHARE, timeout=t).click()

    def decline(self):
        self.find(_DECLINE).click()
