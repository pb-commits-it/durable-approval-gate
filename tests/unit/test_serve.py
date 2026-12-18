import os

import pytest

from approval_gate import serve


def test_socket_activation_needs_systemds_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LISTEN_PID", raising=False)
    with pytest.raises(SystemExit):
        serve.activated_socket()
    monkeypatch.setenv("LISTEN_PID", str(os.getpid() + 1))
    monkeypatch.setenv("LISTEN_FDS", "1")
    with pytest.raises(SystemExit):
        serve.activated_socket()  # passed to another process
    monkeypatch.setenv("LISTEN_PID", str(os.getpid()))
    monkeypatch.setenv("LISTEN_FDS", "2")
    with pytest.raises(SystemExit):
        serve.activated_socket()  # more than one socket


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_hosts_are_accepted(host: str) -> None:
    assert serve.loopback(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "203.0.113.4", "example.com", "::"])
def test_other_hosts_are_refused(host: str) -> None:
    assert not serve.loopback(host)


def test_the_server_refuses_a_public_listen_address(tmp_path: object) -> None:
    with pytest.raises(SystemExit, match="non-loopback"):
        serve.build(serve.parse(["--state-dir", str(tmp_path), "--origin", "http://x", "--listen", "0.0.0.0:8707"]))


def test_the_unsecured_cookie_flag_is_for_loopback_only(tmp_path: object) -> None:
    args = [
        "--state-dir",
        str(tmp_path),
        "--origin",
        "https://field.example",
        "--uds",
        "/tmp/x.sock",
        "--localhost-cookie-without-secure",
    ]
    with pytest.raises(SystemExit, match="loopback"):
        serve.build(serve.parse(args))
