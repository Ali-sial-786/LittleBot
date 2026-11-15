"""Away from home through Tailscale (littlebot/dashboard/remote.py, docs/REMOTE.md): reading Tailscale's state, the
.ts.net name in the Host allowlist only while serve points here and Funnel is off, Funnel requests refused, the
login and Origin checks through the proxy, and links that open away from home."""

from __future__ import annotations

import json
import subprocess

import httpx
import pytest

from littlebot.dashboard import create_app
from littlebot.dashboard.remote import (
    RemoteAccess, RemoteInfo, link_bases, parse_serve, parse_status, probe,
)
from littlebot.testing import make_test_context

from dashboard_fakes import PASSWORD, install_fakes

NAME = "littlebot.tail1234.ts.net"
PORT = 8765
STATUS = {"BackendState": "Running", "Self": {"DNSName": NAME + ".", "TailscaleIPs": ["100.64.0.7", "fd7a::7"]},
          "MagicDNSSuffix": "tail1234.ts.net"}
SERVE = {"TCP": {"443": {"HTTPS": True}},
         "Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}}}}


# ------------------------------------------------------------------ parsing what Tailscale prints
def test_parse_status_strips_the_dot_and_reads_the_addresses():
    assert parse_status(STATUS) == ("Running", NAME, ("100.64.0.7", "fd7a::7"))
    assert parse_status({"BackendState": "NeedsLogin", "Self": None}) == ("NeedsLogin", "", ())
    assert parse_status(None) == ("", "", ())
    assert parse_status({"Self": {"DNSName": "LittleBot.Tail1234.TS.net."}})[1] == NAME


@pytest.mark.parametrize("proxy", [f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}", f"127.0.0.1:{PORT}",
                                   str(PORT), f"http://127.0.0.1:{PORT}/"])
def test_serve_pointing_at_the_dashboard(proxy):
    data = {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": proxy}}}}}
    assert parse_serve(data, NAME, PORT) == (True, False)


@pytest.mark.parametrize("data", [
    {},
    {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}}},  # another port
    {"Web": {f"{NAME}:8443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}}}},  # not 443
    {"Web": {f"other.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}}}},
    {"Web": {f"{NAME}:443": {"Handlers": {"/robot": {"Proxy": f"http://127.0.0.1:{PORT}"}}}}},  # not the root
    {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": f"http://192.168.1.20:{PORT}"}}}}},  # not this machine
    {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Path": "/srv/www"}}}}},
    {"Web": "garbage"},
])
def test_serve_not_pointing_at_the_dashboard(data):
    assert parse_serve(data, NAME, PORT)[0] is False


def test_funnel_anywhere_counts():
    assert parse_serve({**SERVE, "AllowFunnel": {f"{NAME}:443": True}}, NAME, PORT) == (True, True)
    assert parse_serve({**SERVE, "AllowFunnel": {f"{NAME}:8443": True}}, NAME, PORT)[1] is True
    assert parse_serve({**SERVE, "AllowFunnel": {f"{NAME}:443": False}}, NAME, PORT)[1] is False


class FakeTailscale:
    """subprocess.run stand-in: answers ``tailscale status --json`` / ``tailscale serve status --json``."""

    def __init__(self, status=STATUS, serve=SERVE, *, missing=False, fail=None) -> None:
        self.status, self.serve, self.missing, self.fail = status, serve, missing, fail
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        assert kw.get("timeout"), "every tailscale call has a timeout"
        if self.missing:
            raise FileNotFoundError(cmd[0])
        if self.fail and self.fail[0] == cmd[1]:
            return subprocess.CompletedProcess(cmd, 1, "", self.fail[1])
        data = self.status if cmd[1] == "status" else self.serve
        return subprocess.CompletedProcess(cmd, 0, json.dumps(data) if data is not None else "", "")


@pytest.mark.parametrize("fake, problem", [
    (FakeTailscale(), None),
    (FakeTailscale(missing=True), "not_installed"),
    (FakeTailscale(status={**STATUS, "BackendState": "NeedsLogin"}), "not_running"),
    (FakeTailscale(status={"BackendState": "Running", "Self": {"DNSName": ""}}), "no_name"),
    (FakeTailscale(serve=None), "not_serving"),  # nothing set up: serve status prints nothing
    (FakeTailscale(serve={**SERVE, "AllowFunnel": {f"{NAME}:443": True}}), "funnel"),
    (FakeTailscale(fail=("serve", "Access denied: serve config denied")), "no_permission"),
    (FakeTailscale(fail=("status", "failed to connect to local tailscaled; it doesn't appear to be running")),
     "not_running"),
])
def test_probe(monkeypatch, fake, problem):
    monkeypatch.setattr(subprocess, "run", fake)
    info = probe(PORT, clock=lambda: 5.0)
    assert info.problem == problem
    assert info.usable is (problem is None)
    assert info.url == (f"https://{NAME}/" if problem is None else "")
    assert info.installed is (problem != "not_installed")
    for cmd in fake.calls:  # only ever reads
        assert cmd[1:] in (["status", "--json"], ["serve", "status", "--json"])
    pub = info.public()
    assert pub["working"] is (problem is None) and (pub["problem_detail"] is None) == (problem is None)


def test_link_bases_put_tailscale_first():
    urls = ["http://192.168.1.20:8765/", "http://littlebot.local:8765/", "http://127.0.0.1:8765/"]
    remote = f"https://{NAME}/"
    assert link_bases(urls, remote, lan=True) == (
        [f"https://{NAME}", "http://192.168.1.20:8765", "http://littlebot.local:8765", "http://127.0.0.1:8765"],
        True, True)
    assert link_bases(["http://127.0.0.1:8765/"], remote, lan=False) == (
        [f"https://{NAME}", "http://127.0.0.1:8765"], True, True)
    assert link_bases(urls, "", lan=True)[1:] == (True, False)
    assert link_bases(["http://127.0.0.1:8765/"], "", lan=False) == (["http://127.0.0.1:8765"], False, False)


# ------------------------------------------------------------------ the dashboard through tailscale serve
@pytest.fixture
def ctx():
    c = make_test_context()  # no extra allowed hosts: the production default
    install_fakes(c)
    yield c
    c.db.close()


def _app(ctx, info: RemoteInfo):
    app = create_app(ctx)
    remote = app.state.dash.remote
    remote.info = info
    remote._probe = lambda port, command: info  # "Check now" sees the same state (never the real tailscale)
    return app


WORKING = RemoteInfo(installed=True, state="Running", name=NAME, serving=True, problem=None)


def _via_serve(app, **kw) -> httpx.AsyncClient:
    """What tailscale serve looks like to the dashboard: from 127.0.0.1, Host = the .ts.net name."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 41000)),
                             base_url=f"https://{NAME}", **kw)


@pytest.mark.parametrize("info, allowed", [
    (WORKING, True),
    (RemoteInfo(installed=True, state="Running", name=NAME, serving=False, problem="not_serving"), False),
    (RemoteInfo(installed=True, state="Running", name=NAME, serving=True, funnel=True, problem="funnel"), False),
    (RemoteInfo(), False),
])
async def test_the_ts_net_name_only_while_serve_points_here(ctx, info, allowed):
    app = _app(ctx, info)
    async with _via_serve(app) as c:
        r = await c.get("/api/health")
        assert r.status_code == (200 if allowed else 400)
        # another tailnet name, or the right name on another port, is never ours
        assert (await c.get("/api/health", headers={"Host": "other.tail1234.ts.net"})).status_code == 400
        assert (await c.get("/api/health", headers={"Host": f"{NAME}:9999"})).status_code == 400


async def test_remote_off_in_the_config_never_answers_the_name(ctx):
    ctx.config.dashboard.remote = "off"
    app = create_app(ctx)
    app.state.dash.remote.info = WORKING  # even if something set it
    assert app.state.dash.remote.name() == NAME
    await app.state.dash.remote.refresh()
    async with _via_serve(app) as c:
        assert (await c.get("/api/health")).status_code == 400


async def test_funnel_requests_are_refused_whatever_the_state_says(ctx):
    app = _app(ctx, WORKING)
    async with _via_serve(app) as c:
        r = await c.get("/api/health", headers={"Tailscale-Funnel-Request": "?1"})
        assert r.status_code == 403 and "internet" in r.text
        assert (await c.get("/", headers={"Tailscale-Funnel-Request": "?1"})).status_code == 403
        # also on the no-login paths
        assert (await c.get("/share/abcdefghijklmnopqrstuv", headers={"Tailscale-Funnel-Request": "?1"})).status_code == 403
        assert (await c.post("/hooks/doorbell/x", headers={"Tailscale-Funnel-Request": "?1"})).status_code == 403


async def test_login_and_csrf_work_through_the_proxy(ctx):
    app = _app(ctx, WORKING)
    code = app.state.auth.issue_setup_code()
    origin = {"Origin": f"https://{NAME}"}
    async with _via_serve(app) as c:
        r = await c.post("/api/setup", headers=origin, json={"setup_code": code, "password": PASSWORD})
        assert r.status_code == 200, r.text
        csrf = r.json()["csrf_token"]
        assert (await c.get("/api/status")).status_code == 200
        # a state change with the right Origin and token works ...
        r = await c.post("/api/remote/check", headers={**origin, "X-CSRF-Token": csrf}, json={})
        assert r.status_code == 200
        # ... from another site it doesn't
        r = await c.post("/api/remote/check", headers={"Origin": "https://evil.example", "X-CSRF-Token": csrf}, json={})
        assert r.status_code == 403


async def test_remote_card(ctx, monkeypatch):
    app = _app(ctx, WORKING)
    app.state.dash.remote._probe = probe  # the real reader, over a fake tailscale
    code = app.state.auth.issue_setup_code()
    origin = {"Origin": f"https://{NAME}"}
    monkeypatch.setattr(subprocess, "run", FakeTailscale(serve=None))
    async with _via_serve(app) as c:
        csrf = (await c.post("/api/setup", headers=origin, json={"setup_code": code, "password": PASSWORD})).json()["csrf_token"]
        d = (await c.get("/api/remote")).json()
        assert d["working"] is True and d["url"] == f"https://{NAME}/" and d["here"] is True
        assert d["mode"] == "auto" and d["port"] == ctx.config.dashboard.port
        # Check now asks Tailscale again: serve was switched off meanwhile
        d = (await c.post("/api/remote/check", headers={**origin, "X-CSRF-Token": csrf}, json={})).json()
        assert d["working"] is False and d["problem"] == "not_serving" and "setup_tailscale.sh serve" in d["problem_detail"]


async def test_refresh_logs_changes_only(caplog, monkeypatch):
    import logging

    cfg = make_test_context().config.dashboard
    seq = iter([WORKING, WORKING, RemoteInfo(installed=True, problem="not_serving")])
    remote = RemoteAccess(cfg, prober=lambda port, command: next(seq))
    with caplog.at_level(logging.INFO, logger="littlebot.dashboard.remote"):
        for _ in range(3):
            await remote.refresh()
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("works at" in m for m in msgs) == 1
    assert sum("not_serving" in m for m in msgs) == 1
