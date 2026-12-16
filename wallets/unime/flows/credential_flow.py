import logging
import time

from selenium.common.exceptions import (
    StaleElementReferenceException, TimeoutException, WebDriverException)
from selenium.webdriver.support.ui import WebDriverWait

from base import deeplink, interstitials, outcome, progress
from base.flow_context import FlowContext
from providers.base import DeeplinkProvider
from wallets.unime.flows import _failures as failures
from wallets.unime.pages import connection_request_page as connection_screen
from wallets.unime.pages import error_page, result_sheet
from wallets.unime.pages import pin_page as pin_screen
from wallets.unime.pages.connection_request_page import ConnectionRequestPage
from wallets.unime.pages.credential_offer_page import CredentialOfferPage
from wallets.unime.pages.credential_offer_page import on_screen as _offer_on_screen
from wallets.unime.pages.pin_page import PinPage
from wallets.unime.screens import SCREENS

logger = logging.getLogger(__name__)

# unime asks for its password after the deeplink, but not always and not at a fixed moment, so it
# is serviced on every poll pass rather than probed once. The permission dialog is the same story.
# unime shows its "Connection Request" screen before every credential offer, even from an issuer it
# has connected to before. Accepting it is the flow's step, not a verdict on the wallet; the offer
# this test is about comes after it.
_INTERSTITIALS = (
    interstitials.permission_dialog(),
    interstitials.screen_action(
        "connection-request", connection_screen.on_screen,
        lambda driver, ctx: ConnectionRequestPage(driver, **ctx.page_args).accept(),
        max_fires=2,
    ),
    interstitials.screen_action(
        "app-password", pin_screen.on_screen,
        lambda driver, ctx: PinPage(driver, **ctx.page_args).enter_pin(ctx.pin),
    ),
)

_TOAST = "toast"


def _after_accept(driver, timeout: float) -> str:
    """What unime says about the accepted offer: its result sheet's verdict, `_TOAST` for its
    error toast, or "" when it says neither within `timeout`."""
    def said(d):
        if error_page.present(d, 0):
            return _TOAST
        return result_sheet.verdict(d)

    try:
        # The title changes in place and "All done!" closes itself, so a line read can go stale.
        return WebDriverWait(driver, timeout, poll_frequency=0.5,
                             ignored_exceptions=(StaleElementReferenceException,)).until(said)
    except TimeoutException:
        return ""


def run(driver, provider: DeeplinkProvider, credential_name: str, app_package: str,
        pin: str = "", **page_args):
    """Open a credential offer deeplink and accept it in the unime wallet.

    unime is deliberately *not* backgrounded first: unlike heidi and hovi it processes the intent
    with the app in the foreground.
    """
    ctx = FlowContext(
        flow="credential_flow", wallet=SCREENS.name, what=credential_name,
        app_package=app_package, pin=pin,
        device_pin=page_args.get("device_pin", ""), page_args=page_args,
    )
    t = ctx.timeout("credential_offer")
    ctx.url = provider.get(credential_name)

    logger.info(f"[credential_flow] Opening deeplink for '{credential_name}'")
    try:
        deeplink.fire(driver, ctx.url, app_package)
    except WebDriverException as exc:
        logger.info(f"[credential_flow] Android would not route the deeplink: {exc.msg}")
        outcome.raise_refused(driver, SCREENS, ctx, exc, expected="credential offer")

    # unime needs a moment before anything it will show is on screen; polling immediately just
    # burns ticks against the home screen it is still displaying.
    time.sleep(3)

    logger.info("[credential_flow] Waiting for credential offer screen")
    state = outcome.wait_for(driver, SCREENS, ctx, target=_offer_on_screen, timeout=t,
                             interstitials=_INTERSTITIALS)

    if state != outcome.SUCCESS:
        failures.raise_for(state, driver, SCREENS, ctx, expected="credential offer", timeout=t,
                          interstitials=_INTERSTITIALS)

    logger.info("[credential_flow] Credential offer screen — accepting")
    CredentialOfferPage(driver, **page_args).accept()
    action = "accepted the offer for"
    said = _after_accept(driver, timeout=t)
    if said == result_sheet.REFUSED:
        failures.raise_refused_result(driver, SCREENS, ctx, action=action)
    if said == result_sheet.STORED:
        progress.reached(progress.ACCEPT, f"{SCREENS.name} {action} '{credential_name}' and said "
                                          f"\"{result_sheet.DONE}\"")
    else:
        # The toast, or no word at all: the shared check quotes the one, records the other as a
        # step, and the count decides.
        outcome.raise_if_rejected(driver, SCREENS, ctx, action=action)
    logger.info(f"[credential_flow] Credential '{credential_name}' accepted")
