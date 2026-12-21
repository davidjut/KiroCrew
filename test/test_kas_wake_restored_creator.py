"""A conductor brought back by a restart still vouches for the workers it mints after it.

A restored chat reads as marked (``_wake_foreign_wrote``), because nobody knows who
wrote in it before the restart. Its job wakes keep asking. The workers it creates
in this boot start clean, and its live sends into them leave them clean while
nobody but the owner wrote in it since this boot (``deny_override.foreign_since_boot``) and it
runs on a mode the owner set.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard.slot_persistence.metadata_codec import _read_participants


def _chat(key: str, **attrs: Any) -> Any:
    base = {
        "key": key,
        "agent": "kirocrew",
        "linked_session_key": "",
        "mode": "",
        "_others_wrote": False,
        "_wake_foreign_wrote": False,
        "_trust": True,
        "_trust_owner_set": True,
        "_participants": [],
        "_participants_dropped": {},
    }
    return SimpleNamespace(**{**base, **attrs})


class _State(SimpleNamespace):
    yolo = False

    def is_yolo_active(self) -> bool:
        return self.yolo

    def yolo_reaches(self, _slot: Any, **_kw: Any) -> bool:
        return self.yolo


@pytest.fixture
def crew(monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    monkeypatch.setattr(session_tree_projection, "creator_of", lambda _key: None)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    monkeypatch.setattr(dash_bt, "wake_asks_nobody", lambda _t, _s: False)
    # This process's marks start empty for each test.
    monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT", set(), raising=False)
    conductor = _chat("chat-c")
    # Restored by a restart: the session file never says who wrote before it.
    _read_participants(SimpleNamespace(slot=conductor, meta={}))
    worker = _chat("chat-w", agent="kirocrew-worker", _lineage_minted=True, _created_by="chat-c")
    state = _State(_slots={s.key: s for s in (conductor, worker)})
    return state, conductor, worker


def _wake_takes_grant(state: Any, conductor: Any, worker: Any) -> bool:
    vouched = dash_bt.creator_vouches(state, worker, conductor.key)
    deny_override.note_turn_opener(worker, "user", False, creator_sent=vouched)
    deny_override.note_turn_opener(worker, "agent", False, background=True)
    return dash_bt.wake_takes_no_grant(SimpleNamespace(_kas_wake=True), worker) is False


def test_a_restored_conductor_on_owner_trust_vouches_for_a_worker_minted_this_boot(crew):
    state, conductor, worker = crew
    assert conductor._wake_foreign_wrote is True
    assert deny_override.foreign_since_boot("chat-c") is False
    assert _wake_takes_grant(state, conductor, worker) is True
    # The conductor's own job wakes still ask: who wrote before the restart is unknown.
    assert dash_bt.wake_follows_chat_mode(conductor) is False


def test_a_restored_conductor_under_gateway_yolo_vouches_too(crew, monkeypatch):
    from kiro_crew import safety_override

    state, conductor, worker = crew
    conductor._trust = False
    state.yolo = True
    monkeypatch.setattr(
        safety_override, "safety_override", lambda: SimpleNamespace(has_grant=lambda: True)
    )
    assert _wake_takes_grant(state, conductor, worker) is True


@pytest.mark.parametrize(
    "change",
    [
        # A peer wrote into the conductor since this boot.
        lambda s, c, w: deny_override.note_turn_opener(c, "user", False),
        # The worker came back from disk: its lineage was not minted in this boot.
        lambda s, c, w: setattr(w, "_lineage_minted", False),
        # A Trust inheritance or an app set, not the owner.
        lambda s, c, w: setattr(c, "_trust_owner_set", False),
        # No mode at all.
        lambda s, c, w: setattr(c, "_trust", False),
    ],
    ids=["peer-wrote-since-boot", "worker-not-minted-this-boot", "trust-not-owners", "no-mode"],
)
def test_a_restored_conductor_does_not_vouch_otherwise(crew, change):
    state, conductor, worker = crew
    change(state, conductor, worker)
    assert dash_bt.creator_vouches(state, worker, conductor.key) is False
    assert _wake_takes_grant(state, conductor, worker) is False


def test_closing_and_resuming_the_conductor_keeps_this_boots_mark(crew):
    """A resume rebuilds the slot from the session file; the mark is the chat's, not the slot's."""
    state, conductor, worker = crew
    deny_override.note_turn_opener(conductor, "user", False)  # a peer wrote into it
    resumed = _chat("chat-c")
    _read_participants(SimpleNamespace(slot=resumed, meta={"_foreign_since_boot": False}))
    state._slots["chat-c"] = resumed
    assert dash_bt.creator_vouches(state, worker, "chat-c") is False
    assert _wake_takes_grant(state, resumed, worker) is False
