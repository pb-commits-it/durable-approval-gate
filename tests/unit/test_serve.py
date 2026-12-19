import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from approval_gate import config, serve
from approval_gate.app import API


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


def short_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="p07-", dir="/tmp"))  # AF_UNIX paths are limited to about 104 bytes


def test_a_unix_socket_stays_open_for_the_server_with_mode_0660(tmp_path: Path) -> None:
    where = short_dir()
    try:
        path = where / "app.sock"
        (where / "gone").symlink_to(where / "nowhere")
        (where / "gone").rename(path)  # a dangling symlink where the socket goes
        _, cfg = serve.build(
            serve.parse(["--state-dir", str(tmp_path), "--origin", "https://field.example", "--uds", str(path)])
        )
        assert cfg.fd is not None
        os.fstat(cfg.fd)  # still open after build() returned
        assert stat.S_ISSOCK(path.lstat().st_mode) and stat.S_IMODE(path.stat().st_mode) == 0o660
        os.close(cfg.fd)
    finally:
        shutil.rmtree(where, ignore_errors=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_a_stop_does_not_wait_on_an_open_event_stream(tmp_path: Path) -> None:
    port = free_port()
    origin = f"http://localhost:{port}"
    log = (tmp_path / "serve.log").open("wb")
    proc = subprocess.Popen(
        [
            *(sys.executable, "-m", "approval_gate.serve", "--state-dir", str(tmp_path / "state")),
            *("--listen", f"127.0.0.1:{port}", "--origin", origin, "--localhost-cookie-without-secure"),
        ],
        stdout=log,
        stderr=log,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as c:
            for _ in range(200):
                try:
                    if c.get("/healthz").status_code in (200, 503):
                        break
                except httpx.TransportError:
                    time.sleep(0.05)
            assert c.post("/session/", headers={"Origin": origin}).status_code == 201
            assert c.post(f"{API}/sandbox", headers={"Origin": origin}).status_code == 201
            with c.stream("GET", f"{API}/events") as r:
                assert r.status_code == 200
                next(r.iter_lines())
                started = time.monotonic()
                proc.send_signal(signal.SIGINT)  # what Ctrl-C delivers, with a browser tab's stream still open
                # Uvicorn re-raises the signal it caught once it has shut down cleanly.
                assert proc.wait(timeout=config.SHUTDOWN_GRACE.value + 10) in (0, -signal.SIGINT)
                elapsed = time.monotonic() - started
        assert elapsed < config.SHUTDOWN_GRACE.value, elapsed  # the stream ended at once; no grace period used
        log.flush()
        assert b"Application shutdown complete" in (tmp_path / "serve.log").read_bytes()  # the lifespan's stop ran
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        log.close()


def test_the_tick_interval_option() -> None:
    base = ["--state-dir", "/x", "--origin", "http://x", "--uds", "/x.sock"]
    assert serve.parse(base).tick_interval == 60
    assert serve.parse([*base, "--tick-interval", "300"]).tick_interval == 300


@pytest.mark.parametrize("flags", [["--tick-interval", "0"], ["--tick-interval", "-60"], ["--self-tick", "-1"]])
def test_a_tick_interval_that_would_start_stale_is_refused(
    flags: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["--state-dir", "/x", "--origin", "http://x", "--uds", "/x.sock"]
    with pytest.raises(SystemExit) as stopped:
        serve.parse([*base, *flags])
    assert stopped.value.code == 2 and flags[0] in capsys.readouterr().err
    ok = serve.parse([*base, "--tick-interval", "1", "--self-tick", "0"])  # the smallest accepted: 0 means off
    assert (ok.tick_interval, ok.self_tick) == (1, 0)
