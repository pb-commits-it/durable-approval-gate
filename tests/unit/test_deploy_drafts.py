"""The deploy drafts carry the hardening and routing the architecture requires (§2, ADRs 005-008).

These read the files; they don't install or run anything. ``systemd-analyze verify`` needs Linux and the pinned
systemd, so that check is Linux-only and also repeated in the deployment preflight.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SERVICE = (DEPLOY / "field-durable-approval-gate.service.in").read_text()
TICK = (DEPLOY / "field-durable-approval-gate-tick.service").read_text()
SOCKET = (DEPLOY / "field-durable-approval-gate.socket").read_text()
NGINX = (DEPLOY / "nginx/durable-approval-gate.conf").read_text()
HARDENING = [
    "ProtectSystem=strict",
    "ProtectHome=yes",
    "PrivateTmp=yes",
    "PrivateNetwork=yes",
    "RestrictAddressFamilies=AF_UNIX",
    "NoNewPrivileges=yes",
    "CapabilityBoundingSet=\n",
    "SystemCallFilter=@system-service",
    "LimitCORE=0",
    "Slice=field.slice",
]


def directives(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def block(text: str, header: str) -> str:
    """The body of the nginx block that starts with ``header``, braces balanced."""
    start = text.index(header) + len(header)
    depth, i = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return text[start : i - 1]


@pytest.mark.parametrize("line", HARDENING)
def test_service_and_tick_share_the_hardening(line: str) -> None:
    assert line in SERVICE and line in TICK


def test_service_specifics() -> None:
    for line in (
        "Type=notify",
        "Delegate=yes",
        "KillMode=control-group",
        "--socket-activation",
        "--ctl /run/field/durable-approval-gate/ctl.sock",
        "--origin https://field.drbee.me",
        "WatchdogSec=@WATCHDOG_SECONDS@",
        "MemorySwapMax=0",
        "User=field-durable-approval-gate",
    ):
        assert line in SERVICE, line
    rw = next(d for d in directives(SERVICE) if d.startswith("ReadWritePaths="))
    assert {"/var/lib/field/durable-approval-gate", "/run/field-health"} <= set(rw.split("=", 1)[1].split())
    assert "www-data" not in "\n".join(d for d in directives(SERVICE) if "Group" in d)


def test_the_tick_can_reach_ctl_sock_and_nothing_else() -> None:
    rw = next(d for d in directives(TICK) if d.startswith("ReadWritePaths="))
    assert rw == "ReadWritePaths=/run/field/durable-approval-gate"
    assert "Type=oneshot" in TICK and "approval_gate.tick" in TICK
    assert "sqlite" not in "\n".join(directives(TICK)).lower()


def test_the_socket_is_nginx_group_and_0660() -> None:
    for line in ("SocketUser=field-durable-approval-gate", "SocketGroup=www-data", "SocketMode=0660"):
        assert line in SOCKET
    # Its directory gets its owner and group before the socket exists, even before tmpfiles has run at boot.
    assert "ExecStartPre=/usr/bin/systemd-tmpfiles --create /etc/tmpfiles.d/field-durable-approval-gate.conf" in SOCKET


def test_the_coordinator_and_the_timer_share_the_tick_interval() -> None:
    timer = (DEPLOY / "field-durable-approval-gate-tick.timer.in").read_text()
    assert "--tick-interval @TICK_INTERVAL_SECONDS@" in SERVICE
    assert "OnUnitActiveSec=@TICK_INTERVAL_SECONDS@" in directives(timer)


def test_static_files_404_and_unknown_api_paths_never_reach_the_coordinator() -> None:
    static = block(NGINX, "location /support/durable-approval-gate/ {")
    assert "try_files $uri $uri/index.html =404;" in static and "index.html;" in static
    assert "/support/durable-approval-gate/index.html" not in static  # no fallback to the console's HTML
    rest = block(NGINX, "location ^~ /support/durable-approval-gate/api/ {")
    assert "return 404" in rest and "proxy_pass" not in rest


def test_placeholders_are_only_measured_values() -> None:
    timer = (DEPLOY / "field-durable-approval-gate-tick.timer.in").read_text()
    names = set(re.findall(r"@([A-Z_]+)@", "\n".join(directives(SERVICE) + directives(timer))))
    assert names == {
        "ALERT_UNIT",
        "MEMORY_HIGH",
        "MEMORY_MAX",
        "TASKS_MAX",
        "FILE_DESCRIPTORS",
        "COORDINATOR_OOM_SCORE_ADJ",
        "WATCHDOG_SECONDS",
        "TICK_INTERVAL_SECONDS",
    }


def test_nginx_locations_follow_the_routing_rules() -> None:
    body = "\n".join(directives(NGINX))
    for forbidden in ("listen", "default_server", "map_hash_bucket_size", "server_names_hash", "server {"):
        assert forbidden not in body, forbidden
    api = block(NGINX, "location ^~ /support/durable-approval-gate/api/v1/ {")
    assert "auth_request /_field_session_auth;" in api and "proxy_set_header X-Forwarded-For $remote_addr;" in api
    assert 'proxy_set_header X-Field-Sandbox "";' in api  # a client can't supply the authority's metadata
    seed = block(NGINX, "location ^~ /support/durable-approval-gate/seed/ {")
    assert "auth_request" not in seed  # the first view needs no session
    events = block(NGINX, "location = /support/durable-approval-gate/api/v1/events {")
    assert "proxy_buffering off;" in events and "auth_request" in events


def test_tmpfiles_and_sysusers() -> None:
    tmp = (DEPLOY / "tmpfiles.d/field-durable-approval-gate.conf").read_text()
    assert "d /run/field-health 0750 root field-health -" in tmp
    assert "z /run/field/durable-approval-gate 0750 field-durable-approval-gate www-data -" in tmp
    users = (DEPLOY / "sysusers.d/field-durable-approval-gate.conf").read_text()
    assert "m field-durable-approval-gate field-health" in users and "www-data" not in "\n".join(directives(users))


# What systemd's unit parser prints for a broken directive or file. A uninstalled host adds other lines (an
# ExecStart that isn't executable here, a user or group or slice that doesn't exist yet); those are expected.
PARSE_ERRORS = re.compile(
    r"Unknown|Invalid|Failed to parse|Missing '='|Assignment outside of section|not a valid|"
    r"bad unit file|Failed to (?:add|load) (?:dependency|configuration)|Unit configuration has fatal error"
)


@pytest.mark.linux_only
def test_systemd_analyze_verify(tmp_path: Path) -> None:
    """All four units, rendered together so their references to each other resolve, parse without an error."""
    if shutil.which("systemd-analyze") is None:
        pytest.skip("systemd-analyze is not installed here")
    values = {
        "ALERT_UNIT": "",
        "MEMORY_HIGH": "512M",
        "MEMORY_MAX": "768M",
        "TASKS_MAX": "64",
        "FILE_DESCRIPTORS": "1024",
        "COORDINATOR_OOM_SCORE_ADJ": "-100",
        "WATCHDOG_SECONDS": "30",
        "TICK_INTERVAL_SECONDS": "60",
    }
    names = {
        "field-durable-approval-gate.service.in": "field-durable-approval-gate.service",
        "field-durable-approval-gate.socket": "field-durable-approval-gate.socket",
        "field-durable-approval-gate-tick.service": "field-durable-approval-gate-tick.service",
        "field-durable-approval-gate-tick.timer.in": "field-durable-approval-gate-tick.timer",
    }
    units = []
    for source, name in names.items():
        text = (DEPLOY / source).read_text()
        for k, v in values.items():
            text = text.replace(f"@{k}@", v)
        # Every @NAME@ placeholder is filled; a bare "@" is legitimate (SystemCallFilter=@system-service).
        assert not re.search(r"@[A-Z][A-Z0-9_]*@", "\n".join(directives(text))), source
        (tmp_path / name).write_text(text.replace("OnFailure=\n", ""))
        units.append(str(tmp_path / name))
    result = subprocess.run(["systemd-analyze", "verify", "--man=no", *units], capture_output=True, text=True)
    output = (result.stdout + result.stderr).splitlines()
    # Only our drafts count: the verifier also loads the host's own units and may warn about them (a runner's
    # snapd.service, say). A line that names a unit file outside tmp_path is about the host, not these drafts.
    host = re.compile(r"^(/\S+?):\d+:")
    problems = [
        ln
        for ln in output
        if PARSE_ERRORS.search(ln) and not ((m := host.match(ln)) and not m.group(1).startswith(str(tmp_path)))
    ]
    assert problems == [], problems
