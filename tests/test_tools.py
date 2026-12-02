"""Unit tests for the BrickTrack plugin. The network is mocked."""

import io
import json
import urllib.error
import urllib.request

import hermes_plugin_bricktrack as plugin
import pytest
from hermes_plugin_bricktrack import _client


class FakeContext:
    def __init__(self, settings=None):
        self.settings = settings or {}
        self.providers, self.tools = [], {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_web_search_provider(self, provider):
        self.providers.append(provider)

    def register_tool(self, name, toolset, schema, handler, check_fn=None, **kwargs):
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler, "check_fn": check_fn}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Calls(list):
    """Records each request and answers it with the payload given to respond()."""

    def __init__(self, monkeypatch):
        super().__init__()
        self.monkeypatch = monkeypatch

    def respond(self, payload):
        def urlopen(request, timeout):
            self.append({"request": request, "timeout": timeout})
            return FakeResponse(json.dumps(payload).encode())

        self.monkeypatch.setattr(_client._OPENER, "open", urlopen)

    def fail(self, status, body):
        def urlopen(request, timeout):
            self.append({"request": request, "timeout": timeout})
            raise urllib.error.HTTPError(request.full_url, status, "error", {}, io.BytesIO(json.dumps(body).encode()))

        self.monkeypatch.setattr(_client._OPENER, "open", urlopen)

    def unreachable(self):
        def urlopen(request, timeout):
            raise urllib.error.URLError("down")

        self.monkeypatch.setattr(_client._OPENER, "open", urlopen)


@pytest.fixture
def calls(monkeypatch):
    return Calls(monkeypatch)


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setattr(_client, "get_secret", lambda name, default=None: "test-key" if name == _client.KEY_ENV else default)


@pytest.fixture
def no_key(monkeypatch):
    monkeypatch.setattr(_client, "get_secret", lambda name, default=None: default)


def query(request):
    return dict(_client.urllib.parse.parse_qsl(_client.urllib.parse.urlsplit(request.full_url).query))


def assert_auth(request):
    assert request.get_header("User-agent").startswith("hermes-plugin-bricktrack/")
    assert request.get_header("Authorization") == "Bearer test-key"


def tools():
    ctx = FakeContext()
    plugin.register(ctx)
    return ctx.tools


def run(name, args):
    return json.loads(tools()[name]["handler"](args, task_id="t1"))


def test_register_declares_every_tool():
    registered = tools()
    assert sorted(registered) == sorted(['bricktrack_search_sets', 'bricktrack_price_history', 'bricktrack_track_product', 'bricktrack_list_tracked', 'bricktrack_tracked_product', 'bricktrack_update_tracking', 'bricktrack_check_now', 'bricktrack_stop_tracking', 'bricktrack_account'])
    for name, tool in registered.items():
        assert tool["toolset"] == "bricktrack"
        assert tool["schema"]["name"] == name
        assert tool["schema"]["parameters"]["type"] == "object"


def test_tools_hidden_without_key(no_key):
    assert all(tool["check_fn"]() is False for tool in tools().values())


def test_tools_shown_with_key(api_key):
    assert all(tool["check_fn"]() is True for tool in tools().values())


def test_missing_key_returns_an_error(no_key, calls):
    assert "BRICKTRACK_API_KEY" in run('bricktrack_search_sets', {"query": 'millennium falcon'})["error"]
    assert calls == []


def test_missing_required_argument(api_key, calls):
    assert "required" in run('bricktrack_search_sets', {})["error"]
    assert calls == []


@pytest.mark.parametrize("name,args,url", [('bricktrack_search_sets', {'query': 'millennium falcon', 'marketplace': 'de'}, 'https://www.bricktrack.dev/api/v1/search?query=millennium+falcon&marketplace=de'), ('bricktrack_price_history', {'set_number': '75192', 'marketplace': 'de', 'days': 90}, 'https://www.bricktrack.dev/api/v1/history?set_number=75192&marketplace=de&days=90'), ('bricktrack_list_tracked', {'filter': 'drops', 'page': 2}, 'https://www.bricktrack.dev/api/v1/products?filter=drops&page=2'), ('bricktrack_list_tracked', {'set_number': '75192'}, 'https://www.bricktrack.dev/api/v1/products?set_number=75192'), ('bricktrack_tracked_product', {'product_id': 'p_123', 'days': 30}, 'https://www.bricktrack.dev/api/v1/products/p_123?days=30'), ('bricktrack_account', {}, 'https://www.bricktrack.dev/api/v1/account')])
def test_each_tool_calls_its_endpoint(api_key, calls, name, args, url):
    calls.respond({"ok": True})
    assert run(name, args) == {"ok": True}
    request = calls[0]["request"]
    assert request.full_url == url
    assert request.get_method() == "GET"
    assert_auth(request)


def test_api_error_message_is_returned(api_key, calls):
    calls.fail(401, {"error": {"code": "unauthorized", "message": "Invalid API key"}})
    assert run('bricktrack_search_sets', {"query": "x"}) == {"error": "BrickTrack: Invalid API key"}


def test_plain_error_string_is_returned(api_key, calls):
    calls.fail(429, {"error": "Too many searches"})
    assert run('bricktrack_search_sets', {"query": "x"}) == {"error": "BrickTrack: Too many searches"}


def test_network_error(api_key, calls):
    calls.unreachable()
    assert run('bricktrack_search_sets', {"query": "x"}) == {"error": "BrickTrack: could not reach the API"}


def sent_body(request):
    return json.loads(request.data)


def test_track_product(api_key, calls):
    calls.respond({"product_id": "p_123"})
    assert run("bricktrack_track_product", {'product': '75192', 'target_price': 199.99, 'interval_minutes': 1440, 'wait': True}) == {"product_id": "p_123"}
    request = calls[0]["request"]
    assert (request.get_method(), request.full_url) == ("POST", "https://www.bricktrack.dev/api/v1/products")
    assert request.get_header("Content-type") == "application/json"
    assert sent_body(request) == {'product': '75192', 'target_price': 199.99, 'interval_minutes': 1440, 'wait': True}
    assert_auth(request)


def test_update_tracking_sends_only_what_changes(api_key, calls):
    calls.respond({})
    run("bricktrack_update_tracking", {"product_id": "p_123", "paused": True, "target_price": None})
    request = calls[0]["request"]
    assert (request.get_method(), request.full_url) == ("PATCH", "https://www.bricktrack.dev/api/v1/products/p_123")
    assert sent_body(request) == {"paused": True}


def test_update_tracking_can_remove_the_target_price(api_key, calls):
    calls.respond({})
    run("bricktrack_update_tracking", {"product_id": "p_123", "remove_target_price": True})
    assert sent_body(calls[0]["request"]) == {"target_price": None}


def test_check_now_sends_wait_in_the_query(api_key, calls):
    calls.respond({})
    run("bricktrack_check_now", {"product_id": "p_123", "wait": True})
    request = calls[0]["request"]
    assert (request.get_method(), request.full_url) == ("POST", "https://www.bricktrack.dev/api/v1/products/p_123/check?wait=true")
    assert sent_body(request) == {}


def test_stop_tracking(api_key, calls):
    calls.respond({"deleted": True, "product_id": "p_123"})
    assert run("bricktrack_stop_tracking", {"product_id": "p_123"}) == {"deleted": True, "product_id": "p_123"}
    request = calls[0]["request"]
    assert (request.get_method(), request.full_url, request.data) == ("DELETE", "https://www.bricktrack.dev/api/v1/products/p_123", None)


def test_product_id_is_escaped_in_the_path(api_key, calls):
    calls.respond({})
    run("bricktrack_tracked_product", {"product_id": "../account"})
    assert calls[0]["request"].full_url == "https://www.bricktrack.dev/api/v1/products/..%2Faccount"


@pytest.mark.parametrize("name", ['bricktrack_track_product', 'bricktrack_tracked_product', 'bricktrack_update_tracking', 'bricktrack_check_now', 'bricktrack_stop_tracking'])
def test_required_inputs_are_checked_before_any_request(api_key, calls, name):
    assert "is required" in run(name, {})["error"]
    assert calls == []


def test_manifest_lists_every_tool():
    from pathlib import Path

    manifest = (Path(__file__).resolve().parents[1] / "plugin.yaml").read_text()
    listed = {line.strip()[2:] for line in manifest.splitlines() if line.strip().startswith("- bricktrack_")}
    assert listed == set(tools())


def _redirect(url):
    handler = _client._SameOriginRedirects()
    request = urllib.request.Request(_client.BASE_URL + "/account", headers={"Authorization": "Bearer test-key"})
    return handler.redirect_request(request, None, 302, "Found", {}, url)


@pytest.mark.parametrize("url", ["https://attacker.example/api/v1/account", "http://www.bricktrack.dev/api/v1/account",
                                 "https://bricktrack.dev/api/v1/account"])
def test_a_redirect_off_the_api_host_is_refused(url):
    # The key must never follow a redirect to another host, or to plain http.
    with pytest.raises(_client.ApiError):
        _redirect(url)


def test_a_redirect_on_the_api_host_is_followed():
    follow = _redirect("https://www.bricktrack.dev/api/v1/account?page=2")
    assert follow.full_url == "https://www.bricktrack.dev/api/v1/account?page=2"


def test_requests_go_through_the_guarded_opener():
    assert any(isinstance(h, _client._SameOriginRedirects) for h in _client._OPENER.handlers)


def test_a_refused_redirect_comes_back_as_an_error(api_key, monkeypatch):
    def refuse(request, timeout):
        raise _client.ApiError("the API redirected to another address; the request was not followed")

    monkeypatch.setattr(_client._OPENER, "open", refuse)
    assert "redirected" in run('bricktrack_search_sets', {"query": "x"})["error"]
