"""How a provider's response becomes the deeplink a wallet is handed.

`extract_deeplink` is shared by the web provider, which GETs a page, and the api provider, which
calls a backend. They must read a response the same way. When each had its own copy of the scan,
nothing kept them in step.

The href unescape is the case that matters most, because it breaks in a direction that doesn't look
like a harness fault. A page that correctly writes `?client_id=x&amp;request_uri=y` in an attribute
used to come out with a second parameter named `amp;request_uri` — Talao's sandbox verifiers do
exactly this. The wallet then rejects a request with no request_uri, and the matrix blames the
verifier.

The api provider's 4xx handling is pinned for a similar reason. A 4xx is the provider rejecting the
configured request, not a flake. EUDIPLO answers a bad claim set with the exact schema violation,
and retrying the unchanged request twice more only buries that message under two identical
failures.
"""
import json
import urllib.parse
from pathlib import Path

import pytest
import requests

from generate_compact_report import (classify_failure, collection_tallies, device_phrase,
                                     display_state, flow_step, history_footnote,
                                     load_agent_groups, load_agent_types, ranked,
                                     render_history_by_collection, row_label, stage_breakdown,
                                     stat, union_columns, visible_layout)
from providers.api_provider import ApiDeeplinkProvider
from providers.authbound_provider import AuthboundProvider
from providers.factory import get_provider
from providers.multipaz_provider import MultipazProvider
from providers.web_provider import WebDeeplinkProvider, extract_deeplink

OFFER = "openid-credential-offer://?credential_offer_uri=https%3A%2F%2Fissuer.example%2Foffer%2F1"
REQUEST = "openid4vp://?client_id=x509_hash%3Aabc&request_uri=https%3A%2F%2Fverifier.example%2Freq%2F1"


# --- extract_deeplink -----------------------------------------------------------------------------

def test_a_bare_https_body_is_the_deeplink():
    url, _ = extract_deeplink("https://paradym.id/invitation?request_uri=https%3A%2F%2Fx\n")
    assert url == "https://paradym.id/invitation?request_uri=https%3A%2F%2Fx"


def test_a_json_uri_field_is_read():
    url, _ = extract_deeplink('{"uri": "%s", "sessionId": "abc"}' % OFFER)
    assert url == OFFER


def test_a_named_json_field_is_read_instead_of_uri():
    body = '{"authorization_request_uri": "%s", "uri": "https://not-this"}' % REQUEST
    url, _ = extract_deeplink(body, json_field="authorization_request_uri")
    assert url == REQUEST


def test_a_json_field_that_is_not_a_deeplink_is_not_returned_as_one():
    # A plain https value is not an offer, so the key matching is not enough. Handing a wallet a
    # status URL would surface as the wallet rejecting a "bad QR", far from the real cause.
    assert extract_deeplink('{"uri": "https://example.com/status"}') is None


def test_a_deeplink_printed_in_page_source_is_found():
    html = '<html><body><a class="btn">Open</a><p>%s</p></body></html>' % OFFER
    url, _ = extract_deeplink(html)
    assert url == OFFER


def test_an_href_invitation_is_html_unescaped():
    href = "https://app.altme.io/app/download/authorize?client_id=did%3Aweb%3Atalao.co&amp;request_uri=https%3A%2F%2Ftalao.co%2Freq"
    url, _ = extract_deeplink('<a href="%s">Open wallet</a>' % href)
    assert "&amp;" not in url
    assert "&request_uri=" in url


def test_a_raw_ampersand_is_not_mistaken_for_a_legacy_entity():
    # html.unescape would turn "&registration=" into "®istration=": "&reg" is a legacy entity
    # that needs no semicolon. Only complete references like "&amp;" may be decoded.
    href = "https://x.example/authorize?client_id=a&registration=%7B%7D&request_uri=https%3A%2F%2Fr"
    url, _ = extract_deeplink('<a href="%s">go</a>' % href)
    assert url == href


def test_a_json_escaped_url_is_decoded_not_scanned_raw():
    # The link is under a key other than "uri", with its "&" JSON-escaped. Scanning the raw text
    # used to hand a wallet the literal "&".
    body = '{"uri": "https://status.example", "crossDeviceUri": "openid4vp://?a=1\\u0026request_uri=x"}'
    url, _ = extract_deeplink(body)
    assert url == "openid4vp://?a=1&request_uri=x"


def test_a_deeplink_under_any_json_key_is_found_and_https_envelopes_are_skipped():
    # paradym's shape: https invitation envelopes first, the openable deeplink under its own key.
    body = ('{"offerUri": "https://paradym.id/invitation?credential_offer_uri=x", '
            '"offerDeeplinkUri": "%s"}' % OFFER)
    url, _ = extract_deeplink(body)
    assert url == OFFER


def test_a_body_with_no_deeplink_gives_none():
    assert extract_deeplink("<html><body>Nothing to scan here</body></html>") is None


# --- ApiDeeplinkProvider --------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    """Records each call and answers with a canned response."""

    def __init__(self, response):
        self.response = response
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.response

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.response


def _provider(credential, response):
    provider = ApiDeeplinkProvider("https://api.example/", {"case": credential})
    provider._session = FakeSession(response)
    return provider


def test_a_post_sends_the_configured_body_and_headers_and_reads_the_named_field():
    provider = _provider(
        {"type": "verification", "path": "/api/verify", "body": {"useCase": "sports-shop"},
         "headers": {"X-Demo": "1"}, "response_field": "vpTokenQrCode"},
        FakeResponse(text='{"vpTokenQrCode": "%s"}' % REQUEST),
    )
    assert provider.get("case") == REQUEST
    method, url, kwargs = provider._session.calls[0]
    assert (method, url) == ("POST", "https://api.example/api/verify")
    assert kwargs["json"] == {"useCase": "sports-shop"}
    assert kwargs["headers"] == {"X-Demo": "1"}


def test_a_get_sends_no_body():
    # The config carries a body, so this checks that GET drops it rather than that none was set.
    provider = _provider(
        {"type": "issuance", "path": "offer", "method": "GET", "body": {"credentialId": "x"}},
        FakeResponse(text='{"uri": "%s"}' % OFFER),
    )
    assert provider.get("case") == OFFER
    method, _, kwargs = provider._session.calls[0]
    assert method == "GET"
    assert "json" not in kwargs


def test_a_bare_offer_body_is_accepted():
    # walt.id answers its issue call with the deeplink as the whole body, not JSON.
    provider = _provider({"type": "issuance", "path": "/issue"}, FakeResponse(text=OFFER))
    assert provider.get("case") == OFFER


def test_a_4xx_is_not_retried_and_keeps_the_providers_message():
    provider = _provider(
        {"type": "issuance", "path": "/api/issue", "body": {"credentialId": "pid"}},
        FakeResponse(400, '{"error": "data must have required property \'age_in_years\'"}'),
    )
    with pytest.raises(ValueError) as err:
        provider.get("case")
    assert "[no_retry]" in str(err.value)
    assert "age_in_years" in str(err.value)


def test_a_5xx_stays_retryable():
    provider = _provider({"type": "issuance", "path": "/api/issue"}, FakeResponse(503, "busy"))
    with pytest.raises(requests.HTTPError):
        provider.get("case")


@pytest.mark.parametrize("status", [408, 429])
def test_a_timeout_or_rate_limit_stays_retryable(status):
    provider = _provider({"type": "issuance", "path": "/api/issue"}, FakeResponse(status, "slow down"))
    with pytest.raises(requests.HTTPError):
        provider.get("case")


def test_a_named_response_field_that_is_missing_fails_instead_of_taking_another_link():
    provider = _provider(
        {"type": "verification", "path": "/v", "response_field": "authorization_request_uri"},
        FakeResponse(text='{"uri": "%s"}' % REQUEST),
    )
    with pytest.raises(ValueError) as err:
        provider.get("case")
    assert "authorization_request_uri" in str(err.value)
    assert "[no_retry]" in str(err.value)


def test_a_response_without_a_deeplink_is_not_retried():
    provider = _provider({"type": "issuance", "path": "/api/issue"},
                         FakeResponse(text='{"status": "ok"}'))
    with pytest.raises(ValueError, match=r"\[no_retry\]"):
        provider.get("case")


def test_a_missing_path_is_a_config_error_not_a_flake():
    provider = _provider({"type": "issuance"}, FakeResponse(text=OFFER))
    with pytest.raises(ValueError, match=r"\[no_retry\]"):
        provider.get("case")


def test_the_factory_routes_type_api_to_the_api_provider():
    config = {"test_cases": {"x_issuer": {
        "type": "api", "base_url": "https://api.example",
        "credentials": {"credential_issuance": {"type": "issuance", "path": "/issue"}},
    }}}
    assert isinstance(get_provider(config, "x_issuer"), ApiDeeplinkProvider)


def test_a_dotted_response_field_reads_a_nested_deeplink():
    # iGrant's verifier: the by-value link comes first and must not be the one taken.
    body = '{"by_value": {"uri": "%s&request=unsigned"}, "by_reference": {"uri": "%s"}}' % (REQUEST, REQUEST)
    provider = _provider({"type": "verification", "path": "/presentations",
                          "response_field": "by_reference.uri"}, FakeResponse(text=body))
    assert provider.get("case") == REQUEST


def test_a_dotted_response_field_that_stops_short_is_not_a_deeplink():
    provider = _provider({"type": "verification", "path": "/p", "response_field": "by_reference.uri"},
                         FakeResponse(text='{"by_reference": "%s"}' % REQUEST))
    with pytest.raises(ValueError, match=r"\[no_retry\]"):
        provider.get("case")


def test_a_uuid_placeholder_is_fresh_on_every_call():
    # Hovi's playground refuses a sessionId it saw in the last hour.
    provider = _provider({"type": "issuance", "path": "/issue",
                          "body": {"credentialType": "pid-mdoc", "sessionId": "{{uuid}}"}},
                         FakeResponse(text='{"uri": "%s"}' % OFFER))
    provider.get("case")
    provider.get("case")
    first, second = (kwargs["json"] for _, _, kwargs in provider._session.calls)
    assert first["credentialType"] == "pid-mdoc"
    assert first["sessionId"] != second["sessionId"]
    assert len(first["sessionId"]) == 36


class RoutingSession(FakeSession):
    """A FakeSession whose GETs answer by URL, for bodies that fetch part of themselves."""

    def __init__(self, response, pages):
        super().__init__(response)
        self.pages = pages

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.pages.get(url, self.response)


def test_a_get_placeholder_inlines_the_fetched_text_and_joins_a_path_to_base_url():
    provider = _provider({"type": "issuance", "path": "/issue",
                          "body": {"content": "{{get:/bundle.json}}", "protocol": "P"}},
                         FakeResponse(text='{"url": "%s"}' % OFFER))
    provider._session = RoutingSession(FakeResponse(text='{"url": "%s"}' % OFFER),
                                       {"https://api.example/bundle.json": FakeResponse(text='{"resourceType": "Bundle"}')})
    assert provider.get("case") == OFFER
    method, url, kwargs = provider._session.calls[-1]
    assert (method, url) == ("POST", "https://api.example/issue")
    assert kwargs["json"] == {"content": '{"resourceType": "Bundle"}', "protocol": "P"}


def test_a_get_placeholder_whose_file_is_gone_names_the_placeholder_and_is_not_retried():
    provider = _provider({"type": "issuance", "path": "/issue",
                          "body": {"content": "{{get:bundle.json}}"}}, FakeResponse(text=OFFER))
    provider._session = RoutingSession(FakeResponse(text=OFFER),
                                       {"https://api.example/bundle.json": FakeResponse(404, "Not Found")})
    with pytest.raises(ValueError, match=r"placeholder \{\{get:bundle\.json\}\}.*HTTP 404.*\[no_retry\]"):
        provider.get("case")


def test_a_placeholder_inside_longer_text_is_left_alone():
    provider = _provider({"type": "issuance", "path": "/issue", "body": {"note": "id {{uuid}} here"}},
                         FakeResponse(text=OFFER))
    provider.get("case")
    assert provider._session.calls[0][2]["json"] == {"note": "id {{uuid}} here"}


LISSI_WALLET_LINK = ("https://wallet.lissi.io/lite?client_id=redirect_uri%3Ahttps%3A%2F%2Fv.example%2Fresponse"
                     "&request_uri=https%3A%2F%2Fv.example%2Freq%2F1&request_uri_method=post&state=a~b%20c")


def test_rewrite_scheme_turns_a_web_wallet_link_into_a_deeplink_with_the_same_query():
    # Lissi answers with a link into its own web wallet, which Android would open in a browser.
    provider = _provider({"type": "verification", "method": "GET", "path": "/pid-presentation/x",
                          "response_field": "redirectUrl", "rewrite_scheme": "openid4vp"},
                         FakeResponse(text='{"qrCodeUrl": "data:image/png;base64,AAAA", '
                                           '"redirectUrl": "%s"}' % LISSI_WALLET_LINK))
    assert provider.get("case") == (
        "openid4vp://?client_id=redirect_uri%3Ahttps%3A%2F%2Fv.example%2Fresponse"
        "&request_uri=https%3A%2F%2Fv.example%2Freq%2F1&request_uri_method=post&state=a~b%20c")


@pytest.mark.parametrize("field_value", ['"https://wallet.lissi.io/lite"', "null"])
def test_rewrite_scheme_with_a_link_that_has_no_query_is_not_retried(field_value):
    provider = _provider({"type": "verification", "method": "GET", "path": "/pid-presentation/x",
                          "response_field": "redirectUrl", "rewrite_scheme": "openid4vp"},
                         FakeResponse(text='{"redirectUrl": %s}' % field_value))
    with pytest.raises(ValueError, match=r"holds none.*\[no_retry\]"):
        provider.get("case")


@pytest.mark.parametrize("scheme", ["openid4vp://", "openid-credentail-offer"])
def test_a_rewrite_scheme_no_wallet_opens_fails_at_mint_time(scheme):
    # Otherwise the typo surfaces on the device as a wallet that never opened.
    provider = _provider({"type": "verification", "method": "GET", "path": "/x",
                          "response_field": "redirectUrl", "rewrite_scheme": scheme},
                         FakeResponse(text='{"redirectUrl": "%s"}' % LISSI_WALLET_LINK))
    with pytest.raises(ValueError, match=r"not a deeplink scheme.*\[no_retry\]"):
        provider.get("case")


def test_rewrite_scheme_without_a_response_field_is_a_config_error():
    provider = _provider({"type": "issuance", "path": "/pid-issuance",
                          "rewrite_scheme": "openid-credential-offer"},
                         FakeResponse(text='{"redirectUrl": "%s"}' % LISSI_WALLET_LINK))
    with pytest.raises(ValueError, match=r"needs response_field to name the field.*\[no_retry\]"):
        provider.get("case")


def test_rewrite_scheme_drops_the_fragment():
    provider = _provider({"type": "verification", "method": "GET", "path": "/x",
                          "response_field": "redirectUrl", "rewrite_scheme": "openid4vp"},
                         FakeResponse(text='{"redirectUrl": "https://w.example/lite?a=%2F+b&c=d#frag"}'))
    assert provider.get("case") == "openid4vp://?a=%2F+b&c=d"


@pytest.mark.parametrize("typo", ["{{uiid}}", "{{ uuid }}", "{{UUID}}", "{{get:}}"])
def test_an_unknown_placeholder_is_rejected_not_sent_literally(typo):
    provider = _provider({"type": "issuance", "path": "/issue", "body": {"sessionId": typo}},
                         FakeResponse(text=OFFER))
    with pytest.raises(ValueError, match=r"is not a body placeholder.*\[no_retry\]"):
        provider.get("case")
    assert provider._session.calls == []


def test_placeholders_are_filled_inside_nested_bodies():
    provider = _provider({"type": "issuance", "path": "/issue",
                          "body": {"outer": {"ids": ["{{uuid}}", "fixed"]}}}, FakeResponse(text=OFFER))
    provider.get("case")
    ids = provider._session.calls[0][2]["json"]["outer"]["ids"]
    assert len(ids[0]) == 36 and ids[1] == "fixed"


def test_a_get_placeholder_with_an_absolute_url_is_fetched_as_given():
    provider = _provider({"type": "issuance", "path": "/issue",
                          "body": {"content": "{{get:https://files.example/b.json}}"}}, FakeResponse(text=OFFER))
    provider._session = RoutingSession(FakeResponse(text=OFFER),
                                       {"https://files.example/b.json": FakeResponse(text="BUNDLE")})
    provider.get("case")
    assert provider._session.calls[0][1] == "https://files.example/b.json"
    assert provider._session.calls[-1][2]["json"] == {"content": "BUNDLE"}


# --- MultipazProvider -----------------------------------------------------------------------------

MULTIPAZ_PAGE = """<form action="authorize" method="post">
<input type="hidden" name="authorizationCode" value="CODE123"/>
<select id="person" name="person"><option value="">[Not authenticated]</option></select></form>
<script>
    let scope = "mDL";
    let personMap = {"p-lee": {"name": "Lee Tom", "instances": {}},
                     "p-jay": {"name": "Jay Peg", "instances": {"i-jay": "Driving licence"}}};
</script>"""


class MultipazSession:
    """Answers the start GET with the identity page and the POST with the finished page."""

    def __init__(self, start, done):
        self.start, self.done = start, done
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.start

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.done


def _multipaz(start_text, done_text=""):
    start = FakeResponse(text=start_text)
    start.url = "https://issuer.multipaz.org/records/authorize?clientId=x&request_uri=y"
    done = FakeResponse(text=done_text)
    done.url = "https://issuer.multipaz.org/issuer/finish_authorization?code=z"
    provider = MultipazProvider("https://issuer.multipaz.org/",
                                {"case": {"type": "issuance", "configuration_id": "mDL"}})
    provider._session = MultipazSession(start, done)
    return provider


def test_multipaz_posts_the_page_code_for_a_person_who_holds_the_record():
    # Lee Tom is listed first but has no driving licence; an offer for him would have nothing to issue.
    provider = _multipaz(MULTIPAZ_PAGE, '<a href="%s">Open in wallet</a>' % OFFER)
    assert provider.get("case") == OFFER
    (_, start_url, start_kwargs), (_, post_url, post_kwargs) = provider._session.calls
    assert start_url == "https://issuer.multipaz.org/issuer/authorize"
    assert start_kwargs["params"] == {"configuration_id": "mDL", "url_schema": "openid-credential-offer",
                                      "request_uri": "https://pre-authorize.multipaz.org/", "tx_kind": "none"}
    assert post_url == "https://issuer.multipaz.org/records/authorize"
    assert post_kwargs["data"] == {"authorizationCode": "CODE123", "person": "p-jay", "instance": "i-jay"}


def test_multipaz_takes_the_first_person_for_a_record_everyone_has():
    assert MultipazProvider._choose({"p-a": {"instances": {}}, "p-b": {"instances": {}}}, "core") == ("p-a", "")


def test_multipaz_refuses_when_nobody_holds_the_requested_record():
    # An offer for a person without an mDL resolves and then has nothing to issue.
    page = MULTIPAZ_PAGE.replace('{"i-jay": "Driving licence"}', '{}')
    with pytest.raises(ValueError, match=r"holds a 'mDL' record.*\[no_retry\]"):
        _multipaz(page).get("case")


def test_multipaz_with_nobody_listed_is_not_retried():
    page = MULTIPAZ_PAGE.split("let personMap")[0] + "let personMap = {};</script>"
    with pytest.raises(ValueError, match=r"lists nobody.*\[no_retry\]"):
        _multipaz(page).get("case")


def test_multipaz_start_page_rejected_is_not_retried():
    provider = _multipaz(MULTIPAZ_PAGE)
    provider._session.start = FakeResponse(404, "no such configuration")
    with pytest.raises(ValueError, match=r"GET .*issuer/authorize.*HTTP 404.*\[no_retry\]"):
        provider.get("case")


def test_multipaz_says_so_when_the_identity_page_has_changed():
    with pytest.raises(ValueError, match=r"flow has changed.*\[no_retry\]"):
        _multipaz("<html>Something else entirely</html>").get("case")


def test_multipaz_without_an_offer_on_the_last_page_is_not_retried():
    with pytest.raises(ValueError, match=r"\[no_retry\]"):
        _multipaz(MULTIPAZ_PAGE, "<html>Not authenticated</html>").get("case")


def test_multipaz_rejecting_the_person_is_not_retried():
    provider = _multipaz(MULTIPAZ_PAGE)
    provider._session.done = FakeResponse(400, "unknown person")
    with pytest.raises(ValueError, match=r"POST .*records/authorize.*HTTP 400.*\[no_retry\]"):
        provider.get("case")


def test_multipaz_with_an_unreadable_person_list_says_the_flow_has_changed():
    page = MULTIPAZ_PAGE.replace('"instances": {}}', '"instances": {}')  # unbalanced JSON
    with pytest.raises(ValueError, match=r"flow has changed.*\[no_retry\]"):
        _multipaz(page).get("case")


def test_the_factory_routes_type_multipaz_to_the_multipaz_provider():
    config = {"test_cases": {"m_issuer": {
        "type": "multipaz", "base_url": "https://issuer.multipaz.org",
        "credentials": {"credential_issuance": {"type": "issuance", "configuration_id": "pid_mdoc"}},
    }}}
    assert isinstance(get_provider(config, "m_issuer"), MultipazProvider)


# --- the registry ---------------------------------------------------------------------------------
# Checks the committed config/providers.json itself. A credential-typed entry carries what the
# reporting stage reads, so nobody re-derives it from a live issuer that may have moved on.

_REGISTRY = json.loads((Path(__file__).resolve().parents[2] / "config" / "providers.json").read_text())


def _entries():
    for section, suffix in (("issuers", "issuer"), ("verifiers", "verifier")):
        for name, entry in _REGISTRY[section].items():
            yield section, f"{name}_{suffix}", entry


_PROVIDER_CLASSES = {"api": ApiDeeplinkProvider, "multipaz": MultipazProvider,
                     "authbound": AuthboundProvider, None: WebDeeplinkProvider}


@pytest.mark.parametrize("section,row,entry", list(_entries()), ids=[row for _, row, _ in _entries()])
def test_every_registry_entry_gets_the_provider_its_type_names(section, row, entry):
    # get_provider falls back to the web provider for a type it doesn't know, so a typo such as
    # "multpaz" would still build *something*; only the class says whether the type was read.
    if entry.get("type") == "itb":
        pytest.skip("needs ITB credentials to construct")
    assert type(get_provider({"test_cases": {row: entry}}, row)) is _PROVIDER_CLASSES[entry.get("type")]


# Their request names the credential in the vendor's own terms (Hovi's playground type, the IPS
# demo's protocol) or not at all (Lissi's issuance call takes no body; its id "pid" only appears
# in the minted offer), so the recorded configuration id cannot be checked in it.
# The Talao three are exempt for the same reason: their request is only a sandbox page path, and
# the id is in the offer, not in our request.
# eudiplo_honorary and verana are not exempt from checking, only from the plain id check: their
# request does name the credential, in the vendor's own term, so _VENDOR_TERM pins that term to
# the configuration id it stands for and checks it in the request in its own way.
_ID_NOT_IN_REQUEST = {"hovi_playground_pid_mdoc", "hovi_playground_pid_sdjwt", "findynet_ips",
                      "lissi_pid_sdjwt", "talao_pid", "talao_pid_ref", "talao_lpid"}

_VERANA_ID = "https://civil-registry.verandia.playground.testnet.verana.network/vt/schemas-46-jsc.json"
# name: (configuration id the term stands for, how the request names it). "leaf" is a whole value
# somewhere in the request; "query" is a query parameter of some URL in it.
_VENDOR_TERM = {
    "eudiplo_honorary": ("honorary", ("leaf", "honorary-engagement-card")),
    "verana": (_VERANA_ID, ("query", "credential", "verandia-citizen-id")),
}


@pytest.mark.parametrize("name,entry",
                         [(n, e) for n, e in _REGISTRY["issuers"].items()
                          if "credential_configuration_id" in e and n not in _ID_NOT_IN_REQUEST
                          and n not in _VENDOR_TERM])
def test_the_recorded_configuration_id_is_the_one_the_request_asks_for(name, entry):
    # The report describes the configuration named at the top level; an offer for another one
    # would make that description silently wrong.
    assert entry["credential_configuration_id"] in set(_leaves(entry["credentials"]))


@pytest.mark.parametrize("name", list(_VENDOR_TERM))
def test_a_vendor_term_stands_for_the_recorded_configuration_id_and_is_in_the_request(name):
    config_id, term = _VENDOR_TERM[name]
    entry = _REGISTRY["issuers"][name]
    # Changing the configuration without the request, or the request without the configuration,
    # must fail here.
    assert entry["credential_configuration_id"] == config_id
    leaves = set(_leaves(entry["credentials"]))
    if term[0] == "leaf":
        assert term[1] in leaves
    else:
        _, param, value = term
        queries = [urllib.parse.parse_qs(urllib.parse.urlsplit(leaf).query) for leaf in leaves]
        assert any(q.get(param) == [value] for q in queries)


def _leaves(value):
    """Every string in a config structure, so an id must be a whole value, not part of a path."""
    if isinstance(value, dict):
        for v in value.values():
            yield from _leaves(v)
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v)
    elif isinstance(value, str):
        yield value


@pytest.mark.parametrize("section,row,entry",
                         [e for e in _entries() if "credential_type" in e[2]],
                         ids=[row for _, row, entry in _entries() if "credential_type" in entry])
def test_a_credential_typed_entry_carries_its_reporting_identity(section, row, entry):
    ctype = entry["credential_type"]
    assert ctype["name"] and ctype["format"] in ("mso_mdoc", "dc+sd-jwt", "vc+sd-jwt")
    assert ctype.get("doctype" if ctype["format"] == "mso_mdoc" else "vct")
    if section == "issuers":
        assert entry["issuer_metadata"].startswith("https://") and "/.well-known/openid-credential-issuer" in entry["issuer_metadata"]
        assert entry["credential_configuration_id"]


# --- report grouping ------------------------------------------------------------------------------
# Lives here rather than in its own file because it is the other half of the same change: providers
# now carry a "group", and the report sorts rows by it.

def test_groups_are_read_from_the_registry(tmp_path):
    registry = tmp_path / "providers.json"
    registry.write_text('{"issuers": {"hovi": {"group": "Pension demo"}, "plain": {}},'
                        ' "verifiers": {"hovi": {"group": "Pension demo"}}}')
    assert load_agent_groups(registry) == {"hovi_issuer": "Pension demo",
                                           "hovi_verifier": "Pension demo"}


def test_a_missing_registry_gives_no_groups(tmp_path):
    assert load_agent_groups(tmp_path / "missing.json") == {}


def test_a_row_missing_from_the_registry_is_kept_under_other():
    # An older run rendered today can have a provider that has since been removed.
    m = _matrix({"heidi": {"hovi_issuer": _cell("Passed"), "gone_issuer": _cell("Passed")}},
                groups={"hovi_issuer": "Pension demo"})
    layout = visible_layout(m)
    assert layout[-1]["name"] == "Other"
    assert _rows(layout[-1]) == ["gone_issuer"]


def test_a_row_drops_its_role_because_the_heading_already_says_it():
    assert row_label("authbound_issuer") == "Authbound"
    assert row_label("eudiplo_loyalty_verifier") == "EUDIPLO Loyalty"
    assert row_label("talao_pid_issuer") == "Talao PID"


_GROUPS = {"hovi_issuer": "Pension demo", "hovi_verifier": "Pension demo",
           "talao_pid_issuer": "FIDES Community"}


def test_history_is_counted_per_collection_as_passed_out_of_all():
    entry = {"cells": {
        "issuance": {"heidi": {"hovi_issuer": "Passed", "talao_pid_issuer": "Failed:rejected"},
                     "paradym": {"hovi_issuer": "Error:absent", "talao_pid_issuer": "Passed"}},
        "verification": {"heidi": {"hovi_verifier": "Passed"}},
    }}
    assert collection_tallies(entry, _GROUPS) == {"Pension demo": (2, 3), "FIDES Community": (1, 2)}


def test_failures_that_were_ours_are_left_out_of_a_collections_tally():
    # The same cells the overview keeps out of its pass and fail totals: a test setup failure, a
    # lost session, and "harness" as runs recorded before the rename call setup.
    entry = {"cells": {"issuance": {
        "heidi": {"hovi_issuer": "Passed", "talao_pid_issuer": "Failed:setup"},
        "paradym": {"hovi_issuer": "Error:lost_session", "talao_pid_issuer": "Error:harness"},
        "toppan": {"hovi_issuer": "Failed:rejected", "talao_pid_issuer": "Passed"},
    }}}
    assert collection_tallies(entry, _GROUPS) == {"Pension demo": (1, 2), "FIDES Community": (1, 1)}


def test_a_collection_missing_from_a_run_is_absent_not_zero():
    # An older run from before the FIDES providers existed: "not tested" must not read as "0/0".
    entry = {"cells": {"issuance": {"heidi": {"hovi_issuer": "Passed"}}}}
    assert collection_tallies(entry, _GROUPS) == {"Pension demo": (1, 1)}


def test_skipped_cells_are_not_counted_and_unknown_providers_go_under_other():
    entry = {"cells": {"issuance": {"heidi": {"hovi_issuer": "Skipped", "gone_issuer": "Passed"}}}}
    assert collection_tallies(entry, _GROUPS) == {"Other": (1, 1)}


def _run(ts, cells, passed):
    return {"run_ts": ts, "totals": {"Passed": passed}, "cells": {"issuance": {"heidi": cells}},
            "wallets": {}, "no_report": []}


def test_the_collection_history_shows_a_dash_where_a_collection_was_not_run():
    history = [_run("2026-09-01_22-00-00", {"hovi_issuer": "Passed"}, 1),
               _run("2026-09-02_22-00-00", {"hovi_issuer": "Passed", "talao_pid_issuer": "Passed"}, 2)]
    out = render_history_by_collection(history, "2026-09-02_22-00-00", _GROUPS)
    assert 'title="FIDES Community: 1/1 test cases passed"' in out
    # The first run predates the FIDES providers: a dash, not "0/0".
    assert "<td class='coll none' title='Not part of this run'>&mdash;</td>" in out


def test_the_collection_history_is_omitted_without_groups():
    history = [_run("2026-09-01_22-00-00", {"a_issuer": "Passed"}, 1),
               _run("2026-09-02_22-00-00", {"a_issuer": "Passed"}, 1)]
    assert render_history_by_collection(history, "2026-09-02_22-00-00", {}) == ""


# --- what the report shows ------------------------------------------------------------------------
# Rows with no pass are hidden, a wallet column with no pass in a collection is hidden in that
# collection, and a block left with no rows disappears. Totals still count everything.

def _cell(outcome, reason=None):
    return {"outcome": outcome, "reason": reason}


def _matrix(issuance, verification=None, groups=None, types=None):
    """A matrix in collect()'s shape, from {wallet: {agent: cell}} per flow."""
    verification = verification or {}
    wallets = list(dict.fromkeys(list(issuance) + list(verification)))
    return {
        "wallets": wallets,
        "columns": [{"key": w, "wallet": w, "variant": None, "label": w.title(),
                     "no_report": False} for w in wallets],
        "issuance_agents": sorted({a for cells in issuance.values() for a in cells}),
        "verification_agents": sorted({a for cells in verification.values() for a in cells}),
        "issuance": issuance,
        "verification": verification,
        "agent_groups": groups or {},
        "agent_types": types or {},
    }


def _rows(collection):
    return [agent for block in collection["blocks"] for _, agent in block["rows"]]


def test_a_row_with_only_error_and_failed_cells_is_hidden():
    m = _matrix({"heidi": {"good_issuer": _cell("Passed"), "bad_issuer": _cell("Failed", "rejected")},
                 "hovi": {"good_issuer": _cell("Failed"), "bad_issuer": _cell("Error")}})
    [coll] = visible_layout(m)
    assert _rows(coll) == ["good_issuer"]
    # The hidden row still counts towards the collection's total.
    assert (coll["passed"], coll["total"]) == (1, 4)


def test_a_wallet_with_passes_in_one_collection_only_is_hidden_in_the_other():
    groups = {"a_issuer": "A", "b_issuer": "B"}
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")},
                 "hovi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed")}}, groups=groups)
    a, b = visible_layout(m)
    assert (a["name"], a["columns"]) == ("A", ["heidi", "hovi"])
    assert (b["name"], b["columns"]) == ("B", ["heidi"])


def test_a_block_whose_rows_are_all_hidden_disappears():
    groups = {"x_issuer": "C", "y_issuer": "C", "y_verifier": "C"}
    types = {"x_issuer": {"name": "Loyalty", "format": "dc+sd-jwt", "vct": "loyal"},
             "y_issuer": {"name": "PID", "format": "dc+sd-jwt", "vct": "pid"},
             "y_verifier": {"name": "PID", "format": "dc+sd-jwt", "vct": "pid"}}
    m = _matrix({"heidi": {"x_issuer": _cell("Failed"), "y_issuer": _cell("Passed")}},
                {"heidi": {"y_verifier": _cell("Passed")}}, groups=groups, types=types)
    [coll] = visible_layout(m)
    assert [b["title"] for b in coll["blocks"]] == ["PID"]
    assert coll["blocks"][0]["caption"] == "dc+sd-jwt · pid"
    # Issuers before verifiers within a type.
    assert _rows(coll) == ["y_issuer", "y_verifier"]


def test_a_collection_with_no_passes_keeps_its_totals_but_has_no_table():
    m = _matrix({"heidi": {"a_issuer": _cell("Failed")}}, groups={"a_issuer": "A"})
    [coll] = visible_layout(m)
    assert coll["blocks"] == [] and coll["columns"] == [] and coll["total"] == 1


def test_types_with_both_sides_come_first_then_issuer_only_then_verifier_only():
    types = {f"{n}_{r}": {"name": n.upper(), "format": "f", "vct": n}
             for n, r in (("b", "issuer"), ("b", "verifier"), ("a", "issuer"), ("c", "verifier"))}
    groups = {row: "G" for row in types}
    m = _matrix({"w": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Passed")}},
                {"w": {"b_verifier": _cell("Passed"), "c_verifier": _cell("Passed")}},
                groups=groups, types=types)
    [coll] = visible_layout(m)
    assert [b["title"] for b in coll["blocks"]] == ["B", "A", "C"]


def test_timeouts_setup_failures_and_errors_are_inconclusive():
    assert display_state(_cell("Passed")) == "pass"
    assert display_state(_cell("Failed", "rejected")) == "fail"
    assert display_state(_cell("Failed")) == "fail"
    assert display_state(_cell("Failed", "processing")) == "incon"
    assert display_state(_cell("Failed", "harness")) == "incon"
    assert display_state(_cell("Error")) == "incon"
    assert display_state(None) == "none"


def test_credential_types_are_read_from_the_registry(tmp_path):
    registry = tmp_path / "providers.json"
    registry.write_text('{"issuers": {"t": {"credential_type": {"name": "PID", "format": "mso_mdoc",'
                        ' "doctype": "eu.pid"}}, "plain": {}}, "verifiers": {}}')
    assert load_agent_types(registry) == {"t_issuer": {"name": "PID", "format": "mso_mdoc",
                                                       "doctype": "eu.pid"}}


# --- numbers, ranking and the flow line ----------------------------------------------------------

def test_stat_puts_the_rounded_percentage_before_the_fraction():
    assert stat(54, 176) == ('<span class="stat"><span class="pct">31%</span> '
                             '<span class="frac">54/176</span></span>')


def test_stat_rounds_half_up_not_to_even():
    assert "13%" in stat(1, 8)  # 12.5%


def test_stat_shows_zero_passes_as_zero_percent():
    out = stat(0, 10)
    assert "0%" in out and "0/10" in out


def test_stat_without_pct_or_without_a_total_is_the_bare_fraction():
    assert stat(8, 10, pct=False) == '<span class="stat"><span class="frac">8/10</span></span>'
    assert "%" not in stat(0, 0)


def _entry(name, passed, total):
    return {"name": name, "passed": passed, "total": total}


def test_equal_rates_share_a_rank_and_the_next_rank_is_skipped():
    out = ranked([_entry("a", 5, 8), _entry("b", 5, 8), _entry("c", 4, 8)])
    assert [(r, e["name"]) for r, e in out] == [(1, "a"), (1, "b"), (3, "c")]


def test_the_same_rate_ranks_more_passes_first_and_then_by_name():
    out = ranked([_entry("b", 1, 2), _entry("a", 2, 4), _entry("c", 1, 2)])
    # 2/4 has more evidence than 1/2, so they do not tie; b and c tie on rate and passes.
    assert [(r, e["name"]) for r, e in out] == [(1, "a"), (2, "b"), (2, "c")]


def test_a_wallet_shown_in_one_collection_is_in_the_union_and_void_in_the_other():
    groups = {"a_issuer": "A", "b_issuer": "B"}
    m = _matrix({"heidi": {"a_issuer": _cell("Passed"), "b_issuer": _cell("Failed")},
                 "hovi": {"a_issuer": _cell("Failed"), "b_issuer": _cell("Passed")},
                 "ghost": {"a_issuer": _cell("Failed"), "b_issuer": _cell("Error")}}, groups=groups)
    layout = visible_layout(m)
    assert union_columns(m, layout) == ["heidi", "hovi"]
    a, b = layout
    assert "hovi" not in a["columns"] and "hovi" in b["columns"]


def _stage_cell(outcome, reason, stage):
    return {"outcome": outcome, "reason": reason, "stage": stage}


@pytest.mark.parametrize("cell,suite,step", [
    (("open", "rejected"), "issuance", "present"),
    (("present", "processing"), "issuance", "accept"),
    (("present", "no_match"), "verification", "match"),
    (("match", "no_match"), "verification", "match"),
    (("match", "rejected"), "verification", "accept"),
    (("", "unroutable"), "verification", "deliver"),
    (("", "harness"), "issuance", None),
    (("keep", "rejected"), "issuance", "keep"),
])
def test_a_cell_stops_one_step_after_the_furthest_step_it_reached(cell, suite, step):
    stage, reason = cell
    assert flow_step(_stage_cell("Failed", reason, stage), suite) == step


# A PIN-login failure raised as "[setup]" sits under a selenium TimeoutException in the chain.
_PIN_LOG = """
E   selenium.common.exceptions.TimeoutException: Message:
E   RuntimeError: PIN login failed — check 'pin' in config, or set skip_if_done=false to auto-reset (id.paradym.wallet)
E   base.outcome.FlowFailure: [setup] PIN login failed — check 'pin' in config, or set skip_if_done=false to auto-reset (id.paradym.wallet)
"""


def test_a_pin_login_failure_under_a_timeout_is_harness_not_processing():
    category, detail = classify_failure(_PIN_LOG)
    assert category == "harness"
    assert detail.startswith("base.outcome.FlowFailure: [setup] PIN login failed")


def test_an_emulator_is_named_as_one_and_a_phone_by_its_model():
    assert device_phrase({"device_name": "sdk_gphone64_arm64", "platform": "Android",
                          "platform_version": "13"}) == "Emulator \u00b7 Android 13"
    assert device_phrase({"device_name": "moto g24", "platform_version": "14"}) == \
        "Phone (moto g24) \u00b7 Android 14"


def _runs(*stamps):
    return [{"run_ts": ts} for ts in stamps]


def test_the_footnote_counts_earlier_runs_and_gives_their_date_range():
    earlier = _runs(*(f"2026-07-{d:02d}_22-00-00" for d in range(1, 9)),
                    "2026-06-29_22-00-00", "2026-09-06_22-00-00")
    assert history_footnote([], earlier, []) == "10 earlier runs, from 29 Jun to 6 Sep 2026, are not shown."


def test_the_footnote_for_one_earlier_run_is_singular():
    assert history_footnote([], _runs("2026-09-06_22-00-00"), []) == \
        "1 earlier run, on 6 Sep 2026, is not shown."


def test_the_footnote_range_keeps_both_years_when_they_differ():
    out = history_footnote([], _runs("2025-06-29_22-00-00", "2026-09-06_22-00-00"), [])
    assert "from 29 Jun 2025 to 6 Sep 2026" in out


def test_the_footnote_says_how_many_repeated_runs_are_left_out_of_the_shown_range():
    rows = [{"entry": {"run_ts": "2026-11-25_14-39-13"}},
            {"entry": {"run_ts": "2026-09-07_22-00-00"}}]
    out = history_footnote(rows, [], _runs("2026-10-01_22-00-00", "2026-10-02_22-00-00"))
    assert ("2 more runs between 7 Sep and 25 Nov 2026 are left out because they repeat the run "
            "before them: same passes, same test cases, same wallet builds.") in out


def test_the_stage_breakdown_places_failures_and_counts_passes_and_off_flow_cells():
    m = _matrix({"heidi": {"a_issuer": _stage_cell("Failed", "rejected", "open"),
                           "b_issuer": _stage_cell("Failed", "harness", ""),
                           "c_issuer": _stage_cell("Passed", None, "keep")}})
    data = stage_breakdown(m)["issuance"]
    assert data["stages"]["present"]["n"] == 1
    assert data["off_flow"] == 1
    assert data["done"] == 1
