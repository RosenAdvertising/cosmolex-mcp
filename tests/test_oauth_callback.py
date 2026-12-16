"""Exercise the real setup entry point and callback handler with in-memory HTTP."""

import builtins
from io import BytesIO
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from cosmolex_mcp import oauth_callback
from cosmolex_mcp.setup import oauth_flow as setup_flow


@pytest.fixture
def configure(monkeypatch):
    monkeypatch.setattr(setup_flow.sys, "argv", ["setup"])

    def configure(redirect):
        for key in ("API_KEY", "CLIENT_ID", "CLIENT_SECRET"):
            monkeypatch.setenv("COSMOLEX_" + key, "dummy")
        monkeypatch.setenv("COSMOLEX_REDIRECT_URI", redirect)
        monkeypatch.setattr(setup_flow.credentials, "set_secret", lambda *a: "keyring")
        monkeypatch.setattr(setup_flow.credentials, "delete_secret", lambda *a: None)
        exchange = Mock(return_value={"access_token": "dummy"})
        monkeypatch.setattr(setup_flow, "exchange_code", exchange)
        return exchange

    return configure


@pytest.mark.parametrize(
    "redirect",
    [
        "https://attacker.example/callback",
        "http://localhost:8124/callback",
        "http://[::1]:8124/callback",
        "https://127.0.0.1:8124/callback",
        "http://127.0.0.1:8124/callback?query=1",
        "http://127.0.0.1:8124//path",
        "http://127.0.0.1:8124/path?",
        "http://127.0.0.1:8124/path#",
    ],
)
def test_real_setup_refuses_unowned_or_unsupported_callback(
    configure, redirect, capsys, monkeypatch
):
    exchange = configure(redirect)
    bind = Mock(side_effect=AssertionError("must reject before binding"))
    monkeypatch.setattr(oauth_callback, "HTTPServer", bind)
    with pytest.raises(SystemExit) as error:
        setup_flow.main()
    assert error.value.code == 1
    exchange.assert_not_called()
    bind.assert_not_called()
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert (
        "Register an HTTP loopback redirect with the vendor using 127.0.0.1" in output
    )
    assert "response_type=code" not in output
    assert "attacker.example" not in output


def test_real_setup_bind_failure_does_not_advertise_authorization(
    configure, capsys, monkeypatch
):
    exchange = configure("http://127.0.0.1:8770/callback")
    listener = Mock(side_effect=OSError("Address already in use"))
    monkeypatch.setattr(oauth_callback, "HTTPServer", listener)
    with pytest.raises(SystemExit) as error:
        setup_flow.main()
    assert error.value.code == 1
    assert listener.call_args.args[0] == ("127.0.0.1", 8770)
    exchange.assert_not_called()
    captured = capsys.readouterr()
    assert "response_type=code" not in captured.out
    assert "could not receive a valid OAuth callback" in captured.out + captured.err


@pytest.mark.parametrize("callback_path", ["/callback", "/custom/oauth/return"])
@pytest.mark.parametrize("returned_state", ["matching", "wrong", "missing"])
def test_real_setup_http_callback_end_to_end(
    configure, monkeypatch, returned_state, callback_path
):
    redirect = f"http://127.0.0.1:8770{callback_path}"
    exchange = configure(redirect)
    events = []
    response = bytearray()
    params = {}

    class MemoryServer:
        def __init__(self, address, handler):
            assert address == ("127.0.0.1", 8770)
            events.append("listening")
            self.handler = handler

        def handle_request(self):
            assert events == ["listening", "advertised"]
            events.append("request")
            query = {"code": "dummy-code"}
            if returned_state != "missing":
                query["state"] = (
                    params["state"][0] if returned_state == "matching" else "wrong"
                )
            request = (
                f"GET {callback_path}?{urlencode(query)} HTTP/1.0\r\n"
                "Host: 127.0.0.1:8770\r\n\r\n"
            )
            stream = Mock()
            stream.makefile.return_value = BytesIO(request.encode())
            stream.sendall.side_effect = response.extend
            self.handler(stream, ("127.0.0.1", 12345), self)

        def server_close(self):
            events.append("closed")

    original_print = builtins.print

    def observe_print(*args, **kwargs):
        if (
            len(args) == 1
            and isinstance(args[0], str)
            and "response_type=code" in args[0]
        ):
            assert events == ["listening"]
            events.append("advertised")
            params.update(parse_qs(urlsplit(args[0]).query))
            assert params["redirect_uri"] == [redirect]
            assert len(params["state"][0]) >= 43
        original_print(*args, **kwargs)

    # Advance past the receive deadline after one rejected request.
    clock = Mock(side_effect=[0, 1, 181])
    monkeypatch.setattr(oauth_callback, "time", Mock(monotonic=clock))
    monkeypatch.setattr(oauth_callback, "HTTPServer", MemoryServer)
    monkeypatch.setattr(builtins, "print", observe_print)
    if returned_state == "matching":
        setup_flow.main()
        exchange.assert_called_once()
        assert exchange.call_args.args == ("dummy-code", redirect, "dummy", "dummy")
        assert response.startswith(b"HTTP/1.0 200")
        assert b"Cache-Control: no-store" in response
    else:
        with pytest.raises(SystemExit) as error:
            setup_flow.main()
        assert error.value.code == 1
        exchange.assert_not_called()
        assert response.startswith(b"HTTP/1.0 400")
    assert events == ["listening", "advertised", "request", "closed"]
    assert b"dummy-code" not in response
