"""Bots' Slack channel servers over the Kiro relay (``channel_host.slack_relay``).

With ``slack.transport: relay`` a Bot's Slack entry holds no token and opens no
Socket Mode: the gateway hands it the relayed events of the channels its Bots
list and sends its calls on through the relay, on the host token it alone holds.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import anyio
import pytest
from slack_sdk.web import WebClient

from kiro_crew.channel_host import boot
from kiro_crew.channel_host.host import ServerProcess
from kiro_crew.channel_host.settings import BotSpec, ServerSpec
from kiro_crew.channel_host.slack_relay import (
    KEY_ENV,
    NOT_CLAIMED,
    URL_ENV,
    BotRelay,
    claims,
    without_own_app,
)
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.relay_client import services
from kiro_crew.slack.events_inbound import SeenCache
from kiro_crew.slack.relay_inbound import SlackRelayDoor

TEAM = "T0TEAM"
HOST_TOKEN = "relay-host-token-never-in-a-child"


def _entry(name: str, convs: list[str], real: bool = True) -> ServerSpec:
    env = {"SLACK_BOT_TOKEN": f"secret://{name}-bot", "SLACK_APP_TOKEN": f"secret://{name}-app"}
    if real:
        env["CHANNEL_REAL"] = "1"
    return ServerSpec(
        name,
        ("/usr/bin/python3", "-P", "-m", "kirocrew_channel_slack"),
        env,
        name,
        (BotSpec("momo", "dashboard:momo", ("U0OWNER",), allow_conversations=tuple(convs)),),
        "slack",
    )


class _Relay:
    """The relay mode Slack client (``web_api._RelayAsyncWebClient``) as a stub."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.retry_handlers: list[Any] = ["the relay client's own"]

    async def api_call(
        self, method: str, *, json: dict[str, Any] | None = None, data: dict[str, Any] | None = None
    ) -> Any:
        self.calls.append((method, {"json": json} if json is not None else {"form": data}))
        return SimpleNamespace(
            data={"ok": True, "ts": "9.9", "user_id": "UBOT", "team_id": TEAM},
            headers={"x-oauth-scopes": "chat:write,assistant:write", "x-other": "no"},
        )

    async def users_info(self, user: str) -> dict[str, Any]:
        return {"user": {"is_bot": user == "UOTHERBOT"}}


def _event(channel: str, ts: str = "1.1", text: str = "hi <@UBOT>") -> dict[str, Any]:
    return {
        "type": "event_callback",
        "team_id": TEAM,
        "event": {"type": "message", "user": "U0OWNER", "channel": channel, "ts": ts, "text": text},
    }


def _request(body: dict[str, Any], channel: str) -> services.ServiceRequest:
    return services.ServiceRequest(
        "slack", "POST", "/slack/events", f"svc:slack:{TEAM}:{channel}", json.dumps(body).encode()
    )


@pytest.fixture
def dispatched(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []

    async def dispatch_envelope(orch: Any, seen: Any, kind: str, payload: dict) -> None:
        calls.append((kind, payload))

    async def workspace_ok(self: Any) -> bool:
        return True

    monkeypatch.setattr("kiro_crew.slack.events.dispatch_envelope", dispatch_envelope)
    monkeypatch.setattr(SlackRelayDoor, "_workspace_validated", workspace_ok)
    return calls


def test_a_channel_is_a_bot_s_only_when_its_conversation_list_names_it() -> None:
    table = claims(
        [
            _entry("slack-momo", ["C0MOMO", "D0DM"]),
            # Every conversation on its own app; over the shared app, none.
            _entry("slack-empty", []),
            # A loopback stand-in is not real Slack: the relay never serves it.
            _entry("slack-fake", ["C0FAKE"], real=False),
            _entry("slack-late", ["C0MOMO", "C0LATE"]),
        ]
    )
    assert table == {"C0MOMO": "slack-momo", "C0LATE": "slack-late"}


@pytest.mark.asyncio
async def test_a_relayed_message_reaches_the_bot_that_lists_its_channel(
    tmp_path: Path, dispatched: list[tuple]
) -> None:
    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"]), _entry("slack-kiki", ["C0KIKI"])],
        tmp_path,
        client=_Relay,
    )
    orch = SimpleNamespace(
        slack=object(), sessions=None, _handler_tasks=set(), _bot_slack_relay=relay
    )
    door = SlackRelayDoor(orch, SeenCache())
    assert await door(_request(_event("C0KIKI"), "C0KIKI")) == 200
    assert await door(_request(_event("C0BUILTIN"), "C0BUILTIN")) == 200
    await asyncio.gather(*orch._handler_tasks)

    kiki = relay.journals["slack-kiki"].rows
    assert [(r["kind"], r["body"]) for r in kiki] == [("events_api", _event("C0KIKI"))]
    assert relay.journals["slack-momo"].rows == []
    # The built-in Slack gets only the channel no Bot lists.
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN"]


@pytest.mark.asyncio
async def test_without_a_bot_relay_every_event_goes_to_the_built_in_slack(
    dispatched: list[tuple],
) -> None:
    orch = SimpleNamespace(slack=object(), sessions=None, _handler_tasks=set())
    assert await SlackRelayDoor(orch, SeenCache())(_request(_event("C0MOMO"), "C0MOMO")) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0MOMO"]


@pytest.mark.asyncio
async def test_a_bot_s_channel_is_held_until_the_channel_host_has_started(
    monkeypatch: pytest.MonkeyPatch, dispatched: list[tuple]
) -> None:
    specs = [_entry("slack-momo", ["C0MOMO"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    orch = SimpleNamespace(
        slack=object(),
        sessions=None,
        _handler_tasks=set(),
        _slack_transport="relay",
        _cfg=SimpleNamespace(channel_servers=SimpleNamespace(servers={})),
    )
    door = SlackRelayDoor(orch, SeenCache())
    # The door is open before the channel host has built the Bots' relay: a Bot's
    # channel is refused, so the relay has Slack send it again, never routed here.
    assert await door(_request(_event("C0MOMO"), "C0MOMO")) == 503
    assert await door(_request(_event("C0BUILTIN", ts="1.2"), "C0BUILTIN")) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN"]
    # Once the channel host has started, with no Bot relay (say, the entry is denied),
    # the channel is the built-in Slack's again.
    orch._bot_slack_settled = True
    assert await door(_request(_event("C0MOMO", ts="1.3"), "C0MOMO")) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN", "C0MOMO"]


@pytest.mark.asyncio
async def test_the_door_sends_only_a_bot_s_own_channels_on_through_the_relay(
    tmp_path: Path,
) -> None:
    stub = _Relay()
    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"]), _entry("slack-kiki", ["C0KIKI"])],
        tmp_path,
        client=lambda: stub,
    )
    await relay.start()
    try:
        url = relay.url
        assert url.startswith("http://127.0.0.1:")
        momo = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:

            async def call(method: str, body: dict, headers: dict) -> tuple[int, dict, Any]:
                async with http.post(url + method, json=body, headers=headers) as r:
                    return r.status, await r.json(), r.headers

            for bad in ({}, {"Authorization": "Bearer not-a-key"}):
                status, data, _h = await call("chat.postMessage", {"channel": "C0MOMO"}, bad)
                assert status == 401 and data["error"] == "invalid_auth"
            # Another Bot's channel, or one no Bot lists: refused here, never sent.
            for channel in ("C0KIKI", "C0BUILTIN", "D0DM"):
                _s, data, _h = await call("chat.postMessage", {"channel": channel}, momo)
                assert data == {"ok": False, "error": NOT_CLAIMED}
            _s, data, _h = await call("agents.sessions.setStatus", {"channel_id": "C0KIKI"}, momo)
            assert data["error"] == NOT_CLAIMED
            assert stub.calls == []

            _s, data, _h = await call(
                "chat.postMessage", {"channel": "C0MOMO", "text": "hello"}, momo
            )
            assert data["ts"] == "9.9"
            _s, data, headers = await call("auth.test", {}, momo)
            # Its own channel: the relay checks it against one bound to this Crew.
            assert stub.calls[-1] == ("auth.test", {"json": {"channel": "C0MOMO"}})
            # Both channel fields must be its own.
            _s, data2, _h = await call(
                "assistant.threads.setStatus", {"channel": "C0MOMO", "channel_id": "C0KIKI"}, momo
            )
            assert data2["error"] == NOT_CLAIMED
            status, data3, _h = await call("chat.postMessage", {"channel": ["C0MOMO"]}, momo)
            assert (status, data3["error"]) == (200, NOT_CLAIMED)
            # The scope header set_session_status reads; nothing else of the relay's.
            assert headers.get("x-oauth-scopes") == "chat:write,assistant:write"
            assert "x-other" not in headers
        # The server's own client (a form body for the history calls) reaches it too.
        web = WebClient(token=relay.keys["slack-momo"], base_url=url)
        r = await asyncio.to_thread(
            web.api_call, "conversations.history", data={"channel": "C0MOMO", "limit": "5"}
        )
        assert r["ok"] is True
        assert [m for m, _b in stub.calls] == [
            "chat.postMessage",
            "auth.test",
            "conversations.history",
        ]
        # Sent on as the form it came as; Slack reads history arguments from a form only.
        assert stub.calls[2][1] == {"form": {"channel": "C0MOMO", "limit": "5"}}
        # A 429 goes back to the server, which asks the posting policy before a resend.
        assert stub.retry_handlers == []
    finally:
        await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("named,second_ok", [(False, True), (False, False), (True, True)])
@pytest.mark.parametrize("raises", [False, True])
async def test_no_channel_call_tries_claimed_channels_in_sorted_order(
    tmp_path: Path, named: bool, second_ok: bool, raises: bool
) -> None:
    class StaleRelay(_Relay):
        async def api_call(self, method: str, **kwargs: Any) -> Any:
            response = await super().api_call(method, **kwargs)
            channel = kwargs["json"]["channel"]
            if channel == "C0A" or not second_ok:
                response.data = {"ok": False, "error": channel}
                if raises:
                    from slack_sdk.errors import SlackApiError

                    response.status_code = 403
                    raise SlackApiError("channel refused", response)
            return response

    stub = StaleRelay()
    relay = BotRelay([_entry("slack-momo", ["C0B", "C0A"])], tmp_path, client=lambda: stub)
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + "auth.test",
                json={"channel": "C0A"} if named else {},
                headers=headers,
            ) as r:
                data = await r.json()
        assert stub.calls == [
            ("auth.test", {"json": {"channel": channel}})
            for channel in (["C0A"] if named else ["C0A", "C0B"])
        ]
        if named or not second_ok:
            assert data == {"ok": False, "error": "C0A" if named else "C0B"}
        else:
            assert data["ok"] is True and data["team_id"] == TEAM
    finally:
        await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,retryable",
    [
        (aiohttp.ClientConnectionError, True),
        (ConnectionError, True),
        (TimeoutError, False),
        (aiohttp.ServerTimeoutError, False),
        (RuntimeError, False),
    ],
)
async def test_relay_connection_errors_use_the_servers_retryable_error(
    tmp_path: Path, error: type[Exception], retryable: bool
) -> None:
    from kirocrew_channel_slack.server import _CONNECTION_ERRORS

    class BrokenRelay(_Relay):
        async def api_call(self, method: str, **kwargs: Any) -> Any:
            raise error("upstream unavailable")

    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=BrokenRelay)
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + "chat.postMessage", json={"channel": "C0MOMO"}, headers=headers
            ) as r:
                data = await r.json()
        assert data["ok"] is False
        if retryable:
            assert data["error"] in _CONNECTION_ERRORS
        else:
            assert data["error"] == "relay_call_failed"
    finally:
        await relay.stop()


class _LimitedRelay(_Relay):
    async def api_call(self, method: str, **_kw: Any) -> Any:
        from slack_sdk.errors import SlackApiError
        from slack_sdk.web import SlackResponse

        await super().api_call(method, **_kw)
        response = SlackResponse(
            client=None,
            http_verb="POST",
            api_url=method,
            req_args={},
            data={"ok": False, "error": "ratelimited"},
            headers={"Retry-After": "7"},
            status_code=429,
        )
        raise SlackApiError("ratelimited", response)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["chat.postMessage", "auth.test"])
async def test_a_relay_429_reaches_the_server_with_its_retry_after(
    tmp_path: Path, method: str
) -> None:
    stub = _LimitedRelay()
    relay = BotRelay([_entry("slack-momo", ["C0MOMO", "C0OTHER"])], tmp_path, client=lambda: stub)
    await relay.start()
    try:
        momo = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + method,
                json={"channel": "C0MOMO"} if method == "chat.postMessage" else {},
                headers=momo,
            ) as r:
                status, data, after = r.status, await r.json(), r.headers.get("Retry-After")
        assert (status, data["error"], after) == (429, "ratelimited", "7")
        assert stub.calls == [(method, {"json": {"channel": "C0MOMO"}})]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_only_a_row_taken_from_the_relay_in_this_run_is_live(tmp_path: Path) -> None:
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            body = {"offset": 1, "timeout_s": 0}
            async with http.post(relay.url + "events.poll", json=body, headers=headers) as r:
                updates = (await r.json())["updates"]
        assert [(u["update_id"], u["live"]) for u in updates] == [(1, True)]
    finally:
        await relay.stop()
    # A gateway restart reads the row back from the file: not one it took itself.
    again = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    rows = await again.journals["slack-momo"].fetch(1, 0)
    assert [(r["update_id"], r["live"]) for r in rows] == [(1, False)]
    await again.take("events_api", _event("C0MOMO", ts="2.2"), "C0MOMO")
    rows = await again.journals["slack-momo"].fetch(1, 0)
    assert [(r["update_id"], r["live"]) for r in rows] == [(1, False), (2, True)]


def test_the_server_gets_the_door_and_neither_the_bot_s_nor_the_host_s_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.relay_client.token_source import HostCredential

    monkeypatch.setattr(services, "host_credential", lambda: HostCredential(token=HOST_TOKEN))
    spec = _entry("slack-momo", ["C0MOMO"])
    relay = BotRelay([spec], tmp_path, client=_Relay)
    resolved: list[dict[str, str]] = []

    def resolve(env: dict[str, str]) -> dict[str, str]:
        resolved.append(dict(env))
        return {k: v.replace("secret://", "xox-") for k, v in env.items()}

    proc = ServerProcess(
        without_own_app(spec), tmp_path, resolve, host_env=relay.env_for("slack-momo")
    )
    env = proc._child_env()
    # The vault is never asked for the Bot's own tokens.
    assert resolved == [{"CHANNEL_REAL": "1"}]
    assert env[URL_ENV] == relay.url and env[KEY_ENV] == relay.keys["slack-momo"]
    assert not {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"} & set(env)
    assert HOST_TOKEN not in json.dumps(env)


class _Host:
    """``ChannelHost`` as a recorder: what the boot would run."""

    made: list[dict[str, Any]] = []

    def __init__(self, specs: list[ServerSpec], *args: Any, **kwargs: Any) -> None:
        _Host.made.append({"specs": specs, "host_env": kwargs.get("host_env")})

    async def run(self) -> None:
        await asyncio.Event().wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_the_boot_runs_a_slack_entry_over_the_relay_only_in_relay_mode(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_bot_messaging(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", no_bot_messaging
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    _Host.made = []
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    cfg.channel_servers.servers = {
        "slack-momo": {
            "command": ["/usr/bin/python3", "-P", "-m", "kirocrew_channel_slack"],
            "env": {
                "CHANNEL_REAL": "1",
                "SLACK_BOT_TOKEN": "secret://bot",
                "SLACK_APP_TOKEN": "secret://app",
            },
            "channel_type": "slack",
            "bots": {"momo": {"session": "dashboard:momo", "allow_conversations": ["C0MOMO"]}},
        }
    }
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport=transport,
    )
    await boot.start_channel_host(orch, lambda member: True)
    try:
        [made] = _Host.made
        env = made["specs"][0].env
        relay = getattr(orch, "_bot_slack_relay", None)
        if transport == "relay":
            assert env == {"CHANNEL_REAL": "1"}
            assert relay is not None and relay.claims == {"C0MOMO": "slack-momo"}
            assert made["host_env"] == {"slack-momo": relay.env_for("slack-momo")}
        else:
            # Relay off: the entry runs exactly as written, on its own app.
            assert env == cfg.channel_servers.servers["slack-momo"]["env"]
            assert relay is None and made["host_env"] is None
    finally:
        await boot.stop_channel_host(orch)
    assert getattr(orch, "_bot_slack_relay", None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_disabled_builtin_slack_never_starts_a_relay_entry_on_its_own_app(
    transport: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0MOMO"]), _entry("slack-fake", [], real=False)]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=False,
        _slack_transport=transport,
    )
    try:
        await boot.start_channel_host(orch, lambda member: True)
        [made] = _Host.made
        assert made["specs"] == (specs[1:] if transport == "relay" else specs)
        assert made["host_env"] is None
        assert getattr(orch, "_bot_slack_relay", None) is None
        if transport == "relay":
            assert "slack-momo" in caplog.text
            assert "relay's Slack is not running" in caplog.text
    finally:
        await boot.stop_channel_host(orch)


def _relay_server(monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
    from kirocrew_channel_slack import relay_feed, server, socket_feed
    from kirocrew_channel_slack.posture import PostureGate

    seen: list[str] = []

    class Feed(relay_feed.RelayFeed):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen.append("relay feed")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(relay_feed, "RelayFeed", Feed)

    def no_socket(*_a: Any, **_k: Any) -> None:
        raise AssertionError("no Socket Mode over the relay")

    monkeypatch.setattr(socket_feed, "SocketModeClient", no_socket)
    monkeypatch.setattr(PostureGate, "admit_account", lambda self, ids: True)
    monkeypatch.setattr(PostureGate, "exit_when_account_revoked", lambda self: None)

    def auth_test(self: WebClient, **_k: Any) -> Any:
        seen.append(f"{self.base_url} {self.token}")
        return SimpleNamespace(
            get={"user_id": "UBOT", "team_id": TEAM}.get, headers={"x-oauth-scopes": ""}
        )

    monkeypatch.setattr(WebClient, "auth_test", auth_test)
    base = {
        "CHANNEL_REAL": "1",
        "CHANNEL_TYPE": "slack",
        "CHANNEL_SLACK_RELAY_URL": "http://127.0.0.1:9/api/",
        "CHANNEL_SLACK_RELAY_KEY": "door-key",
    }
    return server.create_server({**base, **env}), seen


def test_a_relay_mode_server_needs_no_slack_token_and_has_no_file_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp, seen = _relay_server(monkeypatch)
    assert seen == ["http://127.0.0.1:9/api/ door-key", "relay feed"]
    names = {t.name for t in mcp._tool_manager.list_tools()}
    assert {"send_message", "reply_in_thread", "events_poll"} <= names
    assert not {"upload_file", "download_file", "search"} & names
    assert "cannot be fetched or sent" in (mcp.instructions or "")


def test_a_relay_door_must_be_loopback_and_the_entry_real(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(SystemExit, match="loopback"):
        _relay_server(monkeypatch, CHANNEL_SLACK_RELAY_URL="https://slack.com/api/")
    with pytest.raises(SystemExit, match="CHANNEL_REAL"):
        _relay_server(monkeypatch, CHANNEL_REAL="")


def _feed(tmp_path: Path) -> Any:
    from kirocrew_channel_slack.relay_feed import RelayFeed

    async def call(method: str, **body: Any) -> dict[str, Any]:
        raise AssertionError("not polled here")

    # Name lookups go to a closed loopback port, never to slack.com.
    web = WebClient(base_url="http://127.0.0.1:9/api/")
    return RelayFeed(call, web, "UBOT", tmp_path / "socket-journal.jsonl", 0, team_id=TEAM)


def test_the_server_takes_the_relayed_envelopes_once_and_live_only_as_the_gateway_says(
    tmp_path: Path,
) -> None:
    mention = {**_event("C0MOMO"), "event": {**_event("C0MOMO")["event"], "type": "app_mention"}}
    other_team = {**_event("C0MOMO", ts="3.3"), "team_id": "T0ELSE"}
    feed = _feed(tmp_path)
    feed.take_updates(
        [
            {"update_id": 1, "kind": "events_api", "body": _event("C0MOMO"), "live": True},
            # The same message as a mention: one row.
            {"update_id": 2, "kind": "events_api", "body": mention, "live": True},
            {"update_id": 3, "kind": "events_api", "body": _event("C0MOMO", ts="2.2")},
            {"update_id": 4, "kind": "events_api", "body": other_team, "live": True},
        ]
    )
    rows = anyio.run(feed.fetch, 1)
    assert [(r["message"]["message_id"], r["live"]) for r in rows] == [
        ("1.1", True),
        ("2.2", False),
    ]
    assert rows[0]["message"]["mentions_bot"] is True
    # A restart starts past what it took; the gateway's page again adds nothing.
    again = _feed(tmp_path)
    assert again.cursor == 4
    again.take_updates([{"update_id": 1, "kind": "events_api", "body": _event("C0MOMO")}])
    assert len(anyio.run(again.fetch, 1)) == 2


@pytest.mark.asyncio
async def test_a_relayed_message_reaches_the_bot_s_server_through_the_door(tmp_path: Path) -> None:
    from kiro_crew.testing.wait import async_wait_until
    from kirocrew_channel_slack.relay_feed import RelayFeed
    from kirocrew_channel_slack.server import SlackApi, web_client

    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path / "gw", client=_Relay)
    await relay.start()
    try:
        client = web_client(relay.url, relay.keys["slack-momo"])
        feed = RelayFeed(
            SlackApi(client).web_call, client, "UBOT", tmp_path / "socket-journal.jsonl", 0
        )
        pump = asyncio.create_task(feed.pump())
        await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
        await async_wait_until(lambda: feed.cursor == 1)
        pump.cancel()
        rows = await feed.fetch(1)
        assert [(r["message"]["conversation"], r["live"]) for r in rows] == [("C0MOMO", True)]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_nothing_but_auth_test_leaves_before_the_workspace_passed_the_gate(
    tmp_path: Path,
) -> None:
    stub = _Relay()
    verdict: list[bool | None] = [None]

    async def admitted(channel: str) -> bool | None:
        assert channel == "C0MOMO"
        return verdict[0]

    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"])], tmp_path, client=lambda: stub, admitted=admitted
    )
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:

            async def call(method: str, body: dict) -> dict:
                async with http.post(relay.url + method, json=body, headers=headers) as r:
                    return dict(await r.json())

            assert (await call("auth.test", {}))["ok"] is True
            post = {"channel": "C0MOMO", "text": "hi"}
            assert (await call("chat.postMessage", post))["error"] == "relay_workspace_not_admitted"
            verdict[0] = True
            assert (await call("chat.postMessage", post))["ok"] is True
        assert [m for m, _b in stub.calls] == ["auth.test", "chat.postMessage"]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_concurrent_events_each_get_their_own_number(tmp_path: Path) -> None:
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    await asyncio.gather(
        *(relay.take("events_api", _event("C0MOMO", ts=f"{n}.0"), "C0MOMO") for n in range(20))
    )
    rows = await relay.journals["slack-momo"].fetch(1, 0)
    assert sorted(r["update_id"] for r in rows) == list(range(1, 21))


@pytest.mark.asyncio
async def test_a_compaction_keeps_the_number_a_restart_counts_on_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    for n in range(5):
        await relay.take("events_api", _event("C0MOMO", ts=f"{n}.0"), "C0MOMO")
    # The server took all five: none is left to serve, yet the newest stays on disk.
    assert await relay.journals["slack-momo"].fetch(6, 0) == []
    again = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    assert again.journals["slack-momo"].seq == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_restart_drops_unclaimed_rows_without_reusing_their_numbers(
    tmp_path: Path, legacy: bool
) -> None:
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
    path = relay.journals["slack-momo"].path
    if legacy:
        row = json.loads(path.read_text(encoding="utf-8"))
        row.pop("channel", None)
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    again = BotRelay(
        [_entry("slack-momo", ["C0OTHER"]), _entry("slack-kiki", ["C0MOMO"])],
        tmp_path,
        client=_Relay,
    )
    await again.start()
    try:
        headers = {"Authorization": f"Bearer {again.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                again.url + "events.poll", json={"offset": 1}, headers=headers
            ) as response:
                assert (await response.json())["updates"] == []
        await again.take("events_api", _event("C0OTHER"), "C0OTHER")
        rows = await again.journals["slack-momo"].fetch(1, 0)
        assert [(r["update_id"], r["body"]) for r in rows] == [(2, _event("C0OTHER"))]
        saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        assert saved[-1]["channel"] == "C0OTHER"
    finally:
        await again.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [1, 2])
async def test_compaction_never_blocks_a_page_and_skips_unchanged_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, offset: int
) -> None:
    from unittest.mock import Mock

    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    journal = slack_relay.RelayJournal(tmp_path / "j.jsonl")
    for n in range(3):
        journal.take("events_api", {"n": n}, "C0MOMO")
    original = list(journal.rows)
    saved = journal.path.read_bytes()
    write = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", write)
    rows = await journal.fetch(offset, 0)
    assert [r["update_id"] for r in rows] == list(range(offset, 4))
    assert all(r["live"] for r in rows)
    assert journal.rows == original
    assert journal.path.read_bytes() == saved
    assert write.call_count == (0 if offset == 1 else 1)
    warnings = [r for r in caplog.records if r.name == slack_relay.__name__]
    assert len(warnings) == (0 if offset == 1 else 1)
    if warnings:
        assert warnings[0].levelname == "WARNING"


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_channel", ["", "C0KNOWN", None])
@pytest.mark.parametrize("channel_field", ["channel", "channel_id"])
async def test_boot_probes_the_posts_claimed_channel_before_any_inbound_event(
    monkeypatch: pytest.MonkeyPatch, initial_channel: str | None, channel_field: str
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.slack.relay_inbound import _gate

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0A_STALE", "C0MOMO"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport="relay",
        _tracking_channels=set(),
    )
    probed: list[str] = []

    async def validate() -> bool:
        channel = _gate(orch)
        probed.append(channel)
        return channel in {"C0MOMO", "C0KNOWN"}

    orch._slack_relay_door = (
        None
        if initial_channel is None
        else SimpleNamespace(last_channel=initial_channel, _workspace_validated=validate)
    )
    stub = _Relay()
    monkeypatch.setattr("kiro_crew.channel_host.slack_relay._relay_client", lambda: stub)
    try:
        await boot.start_channel_host(orch, lambda member: True)
        relay = orch._bot_slack_relay
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(relay.url + "auth.test", json={}, headers=headers) as response:
                assert (await response.json())["ok"] is True
            assert probed == []
            async with http.post(
                relay.url + "chat.postMessage",
                json={channel_field: "C0MOMO", "text": "hi"},
                headers=headers,
            ) as response:
                data = await response.json()
        if initial_channel is None:
            assert data == {"ok": False, "error": "relay_workspace_not_admitted"}
            assert probed == []
            assert [method for method, _body in stub.calls] == ["auth.test"]
        else:
            assert data["ok"] is True
            assert probed == [initial_channel or "C0MOMO"]
    finally:
        await boot.stop_channel_host(orch)


def test_a_torn_last_line_is_cut_so_the_next_row_survives_a_restart(tmp_path: Path) -> None:
    from kiro_crew.channel_host.slack_relay import RelayJournal

    path = tmp_path / "j.jsonl"
    whole = json.dumps({"update_id": 1, "kind": "events_api", "body": {}})
    path.write_text(whole + "\n" + '{"update_id": 2, "ki')
    RelayJournal(path).take("events_api", {"n": 2}, "C0MOMO")
    assert [r["body"] for r in RelayJournal(path).rows] == [{}, {"n": 2}]


@pytest.mark.parametrize("between", ["nothing", "failed_truncate", "compaction"])
def test_a_failed_append_is_cut_before_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, between: str
) -> None:
    from kiro_crew.channel_host import slack_relay

    path = tmp_path / "j.jsonl"
    journal = slack_relay.RelayJournal(path)
    if between == "compaction":
        monkeypatch.setattr(slack_relay, "COMPACT_AT", 1)
        journal.take("events_api", {"n": -1}, "C0MOMO")
        journal.take("events_api", {"n": 0}, "C0MOMO")
    fsync = slack_relay.os.fsync
    failed = False

    def fail_once(fd: int) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("fsync failed")
        fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(slack_relay.os, "fsync", fail_once)
        with pytest.raises(OSError, match="fsync failed"):
            journal.take("events_api", {"n": 1}, "C0MOMO")
        if between == "failed_truncate":
            failed = False
            with pytest.raises(OSError, match="fsync failed"):
                journal.take("events_api", {"n": 99}, "C0MOMO")
        elif between == "compaction":
            journal._compact(3)
        journal.take("events_api", {"n": 2}, "C0MOMO")
    expected = [-1, 0, 2] if between == "compaction" else [2]
    assert slack_relay.RelayJournal(path).rows == [
        {"update_id": i, "kind": "events_api", "body": {"n": n}, "channel": "C0MOMO"}
        for i, n in enumerate(expected, 1)
    ]


@pytest.mark.asyncio
async def test_a_bot_that_takes_nothing_has_new_events_refused_not_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dispatched: list[tuple]
) -> None:
    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "MAX_PENDING", 2)
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    orch = SimpleNamespace(
        slack=object(), sessions=None, _handler_tasks=set(), _bot_slack_relay=relay
    )
    door = SlackRelayDoor(orch, SeenCache())
    codes = [await door(_request(_event("C0MOMO", ts=f"{n}.0"), "C0MOMO")) for n in range(3)]
    # The third is asked again later (503); the two taken stay.
    assert codes == [200, 200, 503]
    assert len(relay.journals["slack-momo"].rows) == 2 and dispatched == []
    # Once the server has taken them, a new one fits.
    await relay.journals["slack-momo"].fetch(3, 0)
    assert await door(_request(_event("C0MOMO", ts="9.0"), "C0MOMO")) == 200
