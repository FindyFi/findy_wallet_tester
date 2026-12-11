"""Which outcome screens unime has, for the shared wait loop in base/outcome.py."""
from base.screens import Screens
from wallets.unime.pages import error_page
from wallets.unime.pages.home_page import on_screen as _home_on_screen

SCREENS = Screens(
    name="unime",
    home=_home_on_screen,
    error=error_page.present,
    error_text=error_page.message,

    # Not mapped, so left UNKNOWN rather than claimed absent: a failure message then says they are
    # unmapped instead of implying they were checked and found clean.
    #   processing, success — unime's progress and success come on the result sheet it shows
    #                         after an accept or a share; the flows read that sheet themselves
    #                         (pages/result_sheet.py), after this wait loop is done
    #   no_match            — with nothing to answer a verification request, unime returns to home
    #                         without showing anything; the cause is only in its logcat

    # unime's error toast sits on top of home, so home is visible at the same moment. The loop
    # checks error first, which is what keeps a rejection from reading as `dismissed`. A bare home
    # after delivery is a real `dismissed`: unime dropped the link (no "Dispatching action" and no
    # UserError in logcat). The refusal toast normally appears 0.6-1.5s after delivery, before the
    # wait begins. 5s (hovi's value) is kept as cheap insurance against a slower toast; it only
    # delays a genuine `dismissed`.
    home_grace=5.0,
    processing_grace=0.0,
)
