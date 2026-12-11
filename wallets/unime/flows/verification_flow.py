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
from wallets.unime.pages import verification_review_page as review_screen
from wallets.unime.pages.connection_request_page import ConnectionRequestPage
from wallets.unime.pages.pin_page import PinPage
from wallets.unime.pages.verification_request_page import VerificationRequestPage
from wallets.unime.pages.verification_request_page import on_screen as _request_on_screen
from wallets.unime.pages.verification_review_page import VerificationReviewPage
from wallets.unime.screens import SCREENS

logger = logging.getLogger(__name__)

# unime shows its "Connection Request" screen before the information request, and it waits for a
# tap. Accepting is the flow's step, not a verdict on the wallet: the information request this test
# is about comes after it. Each answer is recorded in the trail. credential_flow handles the same
# screen before credential offers.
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


def _after_share(driver, timeout: float) -> str:
    """What unime says about the shared data: its result sheet's verdict, `_TOAST` for its error
    toast, or "" when it says neither within `timeout`."""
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
    """Open a verification request deeplink and share the requested data in the unime wallet.

    The data is shared in two taps, "Review and share" and then the review's own share button;
    the verdict is read from the result sheet that follows. As in credential_flow, the app is not
    backgrounded first and the URL is never rewritten.
    """
    ctx = FlowContext(
        flow="verification_flow", wallet=SCREENS.name, what=credential_name,
        app_package=app_package, pin=pin,
        device_pin=page_args.get("device_pin", ""), page_args=page_args,
    )
    t = ctx.timeout("credential_offer")
    ctx.url = provider.get(credential_name)

    logger.info(f"[verification_flow] Opening deeplink for '{credential_name}'")
    try:
        deeplink.fire(driver, ctx.url, app_package)
    except WebDriverException as exc:
        logger.info(f"[verification_flow] Android would not route the deeplink: {exc.msg}")
        outcome.raise_refused(driver, SCREENS, ctx, exc, expected="information request")

    time.sleep(3)

    logger.info("[verification_flow] Waiting for the information request")
    state = outcome.wait_for(driver, SCREENS, ctx, target=_request_on_screen, timeout=t,
                             interstitials=_INTERSTITIALS)

    if state != outcome.SUCCESS:
        failures.raise_for(state, driver, SCREENS, ctx, expected="information request", timeout=t,
                          interstitials=_INTERSTITIALS)

    logger.info("[verification_flow] Information request — reviewing")
    VerificationRequestPage(driver, **page_args).review()
    state = outcome.wait_for(driver, SCREENS, ctx, target=review_screen.on_screen, timeout=t,
                             interstitials=_INTERSTITIALS, completes=progress.OPEN)
    if state != outcome.SUCCESS:
        failures.raise_for(state, driver, SCREENS, ctx, expected="review of the data to share",
                           timeout=t, interstitials=_INTERSTITIALS)
    progress.reached(progress.MATCH, "unime offered its review of the data to share")

    logger.info("[verification_flow] Review screen — sharing")
    VerificationReviewPage(driver, **page_args).share()
    action = "shared for"
    said = _after_share(driver, timeout=t)
    if said == result_sheet.REFUSED:
        failures.raise_refused_result(driver, SCREENS, ctx, action=action)
    if said == _TOAST:
        outcome.raise_if_rejected(driver, SCREENS, ctx, action=action)
    if said != result_sheet.STORED:
        # Nothing counts credentials afterwards the way an issuance does, so only the success
        # sheet is a pass; a share with no word from unime, or a toast that has faded, is not.
        raise outcome.FlowFailure(outcome.PROCESSING, (
            f"[{ctx.flow}] {SCREENS.name} {action} '{credential_name}' but showed neither its "
            f"result sheet nor an error within {t:.0f}s. Whether the presentation reached the "
            "verifier is unknown"
        ))
    progress.reached(progress.ACCEPT, f"{SCREENS.name} {action} '{credential_name}' and said "
                                      f"\"{result_sheet.DONE}\"")
    logger.info(f"[verification_flow] Credentials shared for '{credential_name}'")
