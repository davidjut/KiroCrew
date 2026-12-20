"""The refresh grace window is measured on the monotonic clock as well as the wall clock.

See "Multi-tab grace window" in docs/system-specs/modules/dashboard-token-auth.md.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.dashboard import refresh_tokens
from kiro_crew.dashboard.refresh_tokens import RefreshStateManager
from kiro_crew.testing.clock import ManualClock


def test_grace_window_holds_when_the_wall_clock_steps_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wall clock set back an hour does not stretch the 60 s grace window.

    The grace entry lives only in this process, so its age is also read from the
    monotonic clock: past the real window a replay of the head gets no grace and the
    entry is evicted, while a replay inside the window is still absorbed.
    """
    clock = ManualClock()
    clock.install(monkeypatch, refresh_tokens)
    state = RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    state.mark_consumed(
        "jti1", chain_id="c1", exp=clock.time() + 30 * 86400, ip="1.2.3.4", replacement="R"
    )

    clock.advance(30)
    assert state.grace_replacement("c1", "jti1", "1.2.3.4", now=clock.time() - 3600) == "R"

    clock.advance(61)
    assert state.grace_replacement("c1", "jti1", "1.2.3.4", now=clock.time() - 3600) is None

    clock.advance(30)
    state.evict_expired(now=clock.time() - 3600)
    assert "c1" not in state._grace_replacements
