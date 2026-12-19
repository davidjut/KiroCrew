"""A saved MCP sign-in the OAuth server stopped honouring, on the KAS backend.

KAS drops a remote MCP server's saved tokens, and reports ``failedAuthorization``,
only when the token endpoint refuses a refresh with ``invalid_grant``,
``invalid_client`` or ``unauthorized_client``. Any other refusal keeps the tokens
and reports the server ``failed`` without ``failedAuthorization``, so nothing
tracked it for a sign-in and a chat message naming it started none.

The error texts below use the shapes a KAS 3.2.1 engine reported against a local
OAuth server, with transient HTTP statuses added to exercise their classification.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp.mcp_reattempt import MAX_ATTEMPTS, MCP_NOT_CONNECTED, is_refused_sign_in
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.testing.wait import finished

_KEPT = " The sign-in is kept; retry the server when the token endpoint answers again."
_REFUSED_400 = "Sign-in for notes could not be refreshed (token endpoint answered 400)." + _KEPT
_REFUSED_401 = "Sign-in for notes could not be refreshed (token endpoint answered 401)." + _KEPT
_REFUSED_403 = "Sign-in for notes could not be refreshed (token endpoint answered 403)." + _KEPT
_TIMEOUT_408 = "Sign-in for notes could not be refreshed (token endpoint answered 408)." + _KEPT
_TOO_EARLY_425 = "Sign-in for notes could not be refreshed (token endpoint answered 425)." + _KEPT
_THROTTLED_429 = "Sign-in for notes could not be refreshed (token endpoint answered 429)." + _KEPT
_SERVER_ERROR = (
    "Sign-in for notes could not be refreshed (token endpoint answered 500 server_error)." + _KEPT
)
_UNREACHABLE = (
    "Sign-in for notes could not be refreshed (token endpoint could not be reached)." + _KEPT
)


@pytest.mark.parametrize(
    "message",
    [
        _REFUSED_400,
        _REFUSED_401,
        _REFUSED_403,
        "invalid_token",
        "unknown_error",
        "access_denied",
    ],
)
def test_a_refusal_from_the_token_endpoint_reads_as_a_refused_sign_in(message):
    assert is_refused_sign_in(message) is True


@pytest.mark.parametrize(
    "message",
    [
        # A later attempt can succeed with the same tokens, and a sign-in reset
        # would throw them away.
        _TIMEOUT_408,
        _TOO_EARLY_425,
        _THROTTLED_429,
        _SERVER_ERROR,
        _UNREACHABLE,
        "Sign-in for notes could not be refreshed (token endpoint answered 503).",
        # The engine names an error code here only for one it reads as passing.
        "Sign-in for notes could not be refreshed (token endpoint answered 400 server_error).",
        "server_error",
        "temporarily_unavailable",
        # Not an OAuth answer at all.
        "MCP server 'notes' connection timed out after 60000ms",
        "SSE error: Non-200 status code (405)",
        "spawn ENOENT",
        "fetch failed",
        "Unauthorized",
        "",
        None,
        401,
    ],
)
def test_any_other_failure_does_not(message):
    assert is_refused_sign_in(message) is False


def _handle(begun: list) -> AcpSessionHandle:
    def begin(session_id, name):
        begun.append((session_id, name))
        return True

    handle = bare_session_handle()
    handle._session_id = "s1"
    handle._runtime = SimpleNamespace(begin_mcp_sign_in=begin)
    handle._mcp_sign_in_needed = set()
    handle._mcp_sign_in_wanted = set()
    handle._mcp_sign_in_ask = ""
    handle._mcp_sign_in_asked = set()
    handle._mcp_sign_in_completed = set()
    handle._mcp_sign_in_dropped = 0
    handle._mcp_reattempt_waiting = set()
    handle._mcp_reattempt_counts = {}
    handle._mcp_reattempt_dropped = set()
    handle._mcp_reattempt_unacted = set()
    handle._mcp_reattempt_held = set()
    handle._mcp_seen_starting = set()
    handle._mcp_sign_in_probes = {}
    handle._mcp_sign_in_probed = set()
    handle._mcp_sign_in_spent = set()
    handle._mcp_launches = {}
    handle._mcp_network_urls = {}
    handle._session_key = ""
    handle._oauth_emitted_servers = set()
    return handle


def _status(error: str, status: str = "failed") -> JsonRpcMessage:
    server = {"name": "notes", "status": status, "failedAuthorization": False}
    if error:
        server["errorMessage"] = error
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": "s1", "servers": [server]}
    )


@pytest.mark.parametrize(
    "error", [_REFUSED_400, _REFUSED_401, _REFUSED_403, "invalid_token", "unknown_error"]
)
def test_a_refused_saved_sign_in_is_tracked_and_naming_the_server_starts_one(error):
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(error), offer=True)
    assert handle._mcp_sign_in_needed == {"notes"}
    # Being tracked starts nothing: the user asks by naming the server.
    assert begun == []
    assert handle._mcp_reattempt_waiting == set()
    handle.want_mcp_sign_in_named("please sign in to notes")
    handle._offer_mcp_sign_in()
    assert begun == [("s1", "notes")]


@pytest.mark.parametrize(
    "error",
    [_TIMEOUT_408, _TOO_EARLY_425, _THROTTLED_429, _SERVER_ERROR, _UNREACHABLE, "spawn ENOENT"],
)
def test_a_failure_a_retry_can_cure_is_not_offered_a_sign_in(error):
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(error), offer=True)
    handle.want_mcp_sign_in_named("please sign in to notes")
    handle._offer_mcp_sign_in()
    assert handle._mcp_sign_in_needed == set()
    assert begun == []


def test_a_refused_server_that_connects_again_is_no_longer_tracked():
    handle = _handle([])
    handle._note_mcp_sign_in_status(_status(_REFUSED_401), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    assert handle._mcp_sign_in_needed == set()


@pytest.mark.parametrize("error", [_REFUSED_400, _REFUSED_401, _REFUSED_403])
def test_the_session_report_lists_a_refused_sign_in_as_waiting_for_sign_in(error):
    report = McpSessionReport()
    assert report.record_frame(_status(error), owned=True)
    payload = report.payload()
    assert payload["awaiting_auth"] == ["notes"]
    assert payload["failed"] == []
    assert payload["restart_to_load"] == []


@pytest.mark.parametrize("error", [_TIMEOUT_408, _TOO_EARLY_425, _THROTTLED_429, _SERVER_ERROR])
def test_the_session_report_keeps_a_curable_failure_as_failed(error):
    report = McpSessionReport()
    assert report.record_frame(_status(error), owned=True)
    payload = report.payload()
    assert payload["awaiting_auth"] == []
    assert payload["failed"] == ["notes"]


_NOTES_URL = "https://notes.example.edu/mcp"
#: How KAS reports a server whose saved sign-in's refresh never answered.
_HUNG_REFRESH = "MCP server 'notes' connection timed out after 300000ms"


def _hung_refresh_handle(monkeypatch, answer: str, begun: list, reattempted: list, gate=None):
    """A KAS handle mid-turn whose ``notes`` failed on a hung refresh; its probe answers *answer*.

    *gate* is ``(entered, release)``: the probe sets ``entered``, then waits for ``release``.
    """
    from kiro_crew import mcp_discovery, mcp_grant_kas
    from kiro_crew.connections import crew_oauth_proxy

    async def probe_server(server):
        if gate is not None:
            gate[0].set()
            await gate[1].wait()
        server.status = answer
        return server

    async def kas_grant_observed(url):
        # The saved sign-in that stopped working is still in the vault.
        return True

    rows = [mcp_discovery.McpServerInfo(name="notes", url=_NOTES_URL)]
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: rows)
    monkeypatch.setattr(mcp_discovery, "probe_server", probe_server)
    monkeypatch.setattr(mcp_grant_kas, "kas_grant_observed", kas_grant_observed)
    monkeypatch.setattr(crew_oauth_proxy, "is_connection_server", lambda *_: False)
    handle = _handle(begun)
    handle._mcp_network_urls = {"notes": _NOTES_URL}
    handle._runtime.begin_mcp_reattempt = lambda _sid, name: reattempted.append(name) or True
    handle._runtime.reattempts_mcp_servers = True
    handle._runtime.is_alive = lambda: True
    handle._turn_done = asyncio.Event()
    handle._cancelled = False
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._mcp_report.record_frame(_status(_HUNG_REFRESH), owned=True)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    return handle


def _a_turn_start(handle, ask: str = "") -> None:
    """What ``_run_turn`` does at a turn start: match the ask, offer, then re-attempt."""
    if ask:
        handle.want_mcp_sign_in_named(ask)
    handle._match_mcp_sign_in_ask()
    handle._offer_mcp_sign_in()
    handle._reattempt_failed_mcp_servers()


@pytest.mark.parametrize(
    ("ask", "answer", "signs_in"),
    [
        pytest.param("Sign in to notes", "needs_auth", True, id="named-oauth"),
        pytest.param("what is on my list?", "needs_auth", False, id="not-named"),
        pytest.param("Sign in to notes", "ok", False, id="named-no-oauth"),
    ],
)
@pytest.mark.asyncio
async def test_naming_a_server_whose_saved_sign_in_hangs_starts_a_fresh_one(
    monkeypatch, ask, answer, signs_in
):
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, answer, begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # The probe's answer alone starts nothing and keeps the re-attempts.
    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    # A turn whose message does not name it re-attempts it with the saved
    # tokens, and the refresh hangs again; that failure is probed afresh.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert (begun, reattempted) == ([], ["notes"])
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the second probe")
    # The next turn start: the ask is matched and offered before the re-attempts run.
    _a_turn_start(handle, ask)

    assert begun == ([("s1", "notes")] if signs_in else [])
    assert reattempted == (["notes"] if signs_in else ["notes", "notes"])
    assert handle._mcp_report.payload()["awaiting_auth"] == (["notes"] if signs_in else [])


@pytest.mark.asyncio
async def test_naming_a_server_after_its_first_start_timeout_re_attempts_it(monkeypatch):
    """A first start timeout may be a vendor that hung once: its saved sign-in may work again.

    A fresh sign-in would drop it for every KAS chat, so the first message naming
    the server gets the ``startOAuth: false`` re-attempt, never the sign-in.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle, "check my notes")

    assert begun == []
    assert reattempted == ["notes"]
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_first_failure_named_while_its_probe_runs_is_re_attempted_not_held(monkeypatch):
    """Its probe answers after the re-attempt started connecting: that answer is never read."""
    begun: list = []
    reattempted: list = []
    entered, release = asyncio.Event(), asyncio.Event()
    handle = _hung_refresh_handle(
        monkeypatch, "needs_auth", begun, reattempted, gate=(entered, release)
    )
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    first = list(handle._mcp_sign_in_probes.values())
    await finished(entered.wait(), "the sign-in probe to start")
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    release.set()
    await finished(asyncio.gather(*first, return_exceptions=True), "the sign-in probe")

    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_re_attempt_still_connecting_is_not_taken_for_a_sign_in(monkeypatch):
    """A snapshot mid-turn shows the turn's own re-attempt connecting while the ask names it.

    A sign-in started then would drop tokens the connect may still prove good, or
    join a connect that hangs and open no link. The failure it ends in is probed
    afresh, and that answer is what the held ask takes.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=True)

    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert "notes" not in handle._mcp_sign_in_probes
    # The re-attempt fails too: that failure is probed, and its answer is taken.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)
    assert begun == []
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the second probe")

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


@pytest.mark.asyncio
async def test_a_probe_answer_from_before_a_connect_is_not_read_during_it(monkeypatch):
    """A connect the engine started on its own also drops the answer the last failure got."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the second probe")
    # The next drain reads the server connecting again, and the asking turn starts.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    assert begun == []
    assert handle._mcp_report.payload()["awaiting_auth"] == []
    assert handle._mcp_reattempt_waiting == {"notes"}


@pytest.mark.asyncio
async def test_an_asking_turn_holds_the_re_attempt_its_probe_may_replace(monkeypatch):
    """The failure is read at the asking turn's own drain, so its probe answers after the match.

    The turn start skips that server's re-attempt: a reset in flight would hold the
    runtime's slot when the answer lands, and the sign-in starts then instead.
    """
    begun: list = []
    reattempted: list = []
    entered, release = asyncio.Event(), asyncio.Event()
    handle = _hung_refresh_handle(
        monkeypatch, "needs_auth", begun, reattempted, gate=(entered, release)
    )
    # One re-attempt with the saved tokens hangs too; the asking turn's drain
    # reads it connecting and then failed.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    assert not any(probe.done() for probe in handle._mcp_sign_in_probes.values())
    _a_turn_start(handle, "Sign in to notes")
    assert begun == []
    assert reattempted == ["notes"]
    assert handle.is_turn_active
    release.set()
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes"]
    assert handle._mcp_reattempt_waiting == set()
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


def _dropped_call(name: str) -> dict:
    """A KAS MCP call to *name* that found its connection gone, as the engine reports it."""
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call-1",
        "status": "failed",
        "title": f"@{name}/list",
        "rawOutput": {"response": "Not connected", "message": MCP_NOT_CONNECTED},
        "_meta": {"kiro": {"serverName": name, "toolOrigin": "default"}},
    }


@pytest.mark.asyncio
async def test_naming_a_server_that_connected_since_its_probe_re_attempts_it(monkeypatch):
    """A probe's answer is spent once the server connects: its later drop is reconnected.

    The connect follows the probed failure with no ``connecting`` entry between, so
    the answer is still held when the server drops and a message names it.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # Its re-attempt hangs too, and that failure's probe answers needs_auth.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the second probe")
    # The engine connects it with the saved tokens, and a later call finds it dropped.
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    handle._note_mcp_call_disconnected(_dropped_call("notes"))
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_sign_in_probes["notes"].result() is True
    # A turn start whose ask names it.
    _a_turn_start(handle, "Sign in to notes")

    # The tokens it connected with are kept: a re-attempt, never a fresh sign-in.
    assert begun == []
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_server_that_connected_is_taken_only_after_a_later_re_attempt_fails(monkeypatch):
    """After a connect, only the failure of a re-attempt sent since lets a message take it."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # One re-attempt connects on the saved tokens.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    # The engine's own reconnect hangs on the refresh.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "any probe of it")
    _a_turn_start(handle, "Sign in to notes")

    # No re-attempt was sent since the connect: one goes first, on the saved tokens.
    assert begun == []
    assert reattempted == ["notes", "notes"]
    # That turn ends, as ``_run_turn`` ends it; the re-attempt hangs too, and
    # its failure's probe answers needs_auth.
    handle._mcp_sign_in_ask = ""
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the next probe")
    _a_turn_start(handle, "Sign in to notes")

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


@pytest.mark.asyncio
async def test_a_server_that_used_every_re_attempt_gets_one_after_it_connects(monkeypatch):
    """A connect gives back one re-attempt, so the next failure is not left with none."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    for _ in range(MAX_ATTEMPTS):
        await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the probe")
        _a_turn_start(handle)
        handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
        handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the last probe")
    assert reattempted == ["notes"] * MAX_ATTEMPTS
    # The engine connects it on the saved tokens; its later reconnect hangs.
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "any probe of it")
    _a_turn_start(handle, "Sign in to notes")

    assert begun == []
    assert reattempted == ["notes"] * (MAX_ATTEMPTS + 1)


@pytest.mark.asyncio
async def test_a_spent_servers_failure_listed_before_its_re_attempt_is_not_taken(monkeypatch):
    """A spent server has no probe for its re-attempt to drop: its old failure is still marked."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    # Its reconnect hangs, and the next turn re-attempts it on the saved tokens.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle)
    assert reattempted == ["notes", "notes"]
    # A snapshot the host sent before it processed that reset.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)

    assert "notes" not in handle._mcp_sign_in_probes
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "any probe of it")
    _a_turn_start(handle, "Sign in to notes")
    assert begun == []
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_held_re_attempt_whose_probe_finds_no_sign_in_is_sent_in_that_turn(monkeypatch):
    """A named server held for its probe's answer, which says no sign-in, reconnects at once.

    Holding it for an answer that cannot take it must not cost the asking turn its
    ``startOAuth: false`` re-attempt, and the answer sends that re-attempt once.
    """
    begun: list = []
    reattempted: list = []
    entered, release = asyncio.Event(), asyncio.Event()
    handle = _hung_refresh_handle(monkeypatch, "ok", begun, reattempted, gate=(entered, release))
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    release.set()
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")

    assert begun == []
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_reattempt_counts == {"notes": 2}
    # That re-attempt fails too, and its probe finds no sign-in either: nothing
    # holds it now, so the answer sends nothing more in this turn.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=True)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the next probe")
    assert begun == []
    assert reattempted == ["notes", "notes"]


@pytest.mark.asyncio
async def test_a_failure_listed_before_the_re_attempt_was_acted_on_is_not_taken(monkeypatch):
    """The reset goes out in the background: a ``failed`` entry can still be the old one.

    Taking that failure's answer would sign the server in while its re-attempt
    connects. Only a failure listed after an entry shows the host acting on the
    reset is probed, and that answer is what the held ask takes.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    # A snapshot the host sent before it processed the reset.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "a stale probe")
    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []
    # The host starts the reset, and that connect fails too.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=True)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the probe")

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


@pytest.mark.asyncio
async def test_a_failure_after_a_re_attempt_joined_a_running_connect_is_probed(monkeypatch):
    """A re-attempt sent while the server reads ``connecting`` has no older failure to replace.

    The engine can join the connect already running and list no entry for the
    reset, so the ``failed`` entry that follows is that connect's own result.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    assert "notes" not in handle._mcp_sign_in_probes
    # The next turn starts while the latest entry still reads ``connecting``.
    _a_turn_start(handle)
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_reattempt_counts == {"notes": 2}
    # That connect ends in a start timeout, with no entry between.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)

    assert "notes" in handle._mcp_sign_in_probes
    assert "notes" not in handle._mcp_reattempt_unacted
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the second probe")


@pytest.mark.asyncio
async def test_a_named_server_whose_re_attempt_is_unacted_on_is_not_taken(monkeypatch):
    """A ``needs_auth`` answer does not take a server while its reset waits for the host."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    probe = handle._mcp_sign_in_probes.get("notes")
    assert probe is not None and probe.result() is True
    handle._mcp_reattempt_counts["notes"] = 1
    handle._mcp_reattempt_unacted.add("notes")
    handle.want_mcp_sign_in_named("Sign in to notes")
    handle._match_mcp_sign_in_ask()
    handle._offer_mcp_sign_in()

    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_held_re_attempt_whose_probe_lands_after_the_turn_waits_for_the_next(
    monkeypatch,
):
    """The answer re-attempts a held server only while the asking turn still reads."""
    begun: list = []
    reattempted: list = []
    entered, release = asyncio.Event(), asyncio.Event()
    handle = _hung_refresh_handle(monkeypatch, "ok", begun, reattempted, gate=(entered, release))
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    # The asking turn ends before the probe answers.
    handle._turn_done.set()
    assert not handle.is_turn_active
    release.set()
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")

    assert begun == []
    assert reattempted == ["notes"]
    assert handle._mcp_reattempt_counts == {"notes": 1}
