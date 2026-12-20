"""A cron child that exits while a process it started still holds its output.

``communicate()`` reads until both pipes end, so a command such as ``sleep 30 &
echo started`` exits at once and its run still reaches the timeout. That run reads
its result as after a normal end, and the process left holding the pipes is left
running, for the command runner and the script runner alike. A child still
running at the timeout is killed with its group as before (the timeout tests in
``test_cron_script_more_coverage.py``).
"""

from __future__ import annotations

import gc
import logging
import shlex
import subprocess
import sys
import weakref
from pathlib import Path
from unittest.mock import patch

import pytest
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)

from kiro_crew import cron_script, platform_compat
from kiro_crew.cron_script import run_command_sandboxed, run_script_sandboxed
from kiro_crew.git_coord_output import MAX_HELD_READS
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.skipif(
    not platform_compat.IS_POSIX, reason="Windows keeps timing such a run out"
)


@pytest.fixture
def unwrapped(posix_test_shell, tmp_path, monkeypatch, _floor_monkeypatch):
    """The real runners with the sandbox and cgroup wraps as identity, as in
    ``test_cron_cancel.py``: what is under test is the read, not the sandbox."""
    monkeypatch.chdir(tmp_path)
    _floor_monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    with (
        patch("kiro_crew.cron_script.wrap_argv", side_effect=lambda argv, **k: (list(argv), None)),
        patch("kiro_crew.cron_script.cgroup_scope_argv", side_effect=lambda argv: argv),
        patch("kiro_crew.cron_script._resolve_command_shell", return_value=posix_test_shell),
    ):
        yield


@pytest.fixture
def leftovers():
    """The pids a test's command left running, killed at its end whatever it asserted."""
    pids: list[int] = []
    yield pids
    for pid in pids:
        platform_compat.kill_pid(pid, platform_compat.SIGKILL)
    # Each held read ends once its killed process's pipes close.
    wait_until(
        lambda: not any(isinstance(p, tuple) for p in cron_script._HELD_PIPES),
        describe=lambda: cron_script._HELD_PIPES,
    )


def test_a_command_that_exited_0_is_ok_though_a_process_it_started_holds_its_output(
    unwrapped, leftovers
):
    # The shell exits at once; the sleep it started holds the pipes past the timeout.
    result = run_command_sandboxed(
        "sleep 30 & echo $!", timeout=5, job_id="held"  # flake-ok: the run must reach its timeout
    )
    leftover = result["output"].strip()
    if leftover.isdigit():
        leftovers.append(int(leftover))

    assert result == {"status": "ok", "output": f"{leftover}\n", "exit_code": 0}
    assert platform_compat.pid_exists(int(leftover)), "the process the command started was stopped"


def test_a_script_that_returned_is_ok_though_a_process_it_started_holds_its_output(
    unwrapped, leftovers, tmp_path
):
    crons = tmp_path / ".kirocrew" / "crons"
    crons.mkdir(parents=True)
    script = crons / "starts.py"
    script.write_text(
        "import subprocess\n"
        "def run(ctx):\n"
        f"    child = subprocess.Popen([{sys.executable!r}, '-c', 'import time; time.sleep(30)'])\n"
        "    print(child.pid)\n",
        newline="\n",
        encoding="utf-8",
    )
    with patch("pathlib.Path.home", return_value=tmp_path):
        result = run_script_sandboxed(
            f"{script}:run", "sj-held", timeout=10  # flake-ok: the run must reach its timeout
        )
    leftover = result["output"].strip()
    if leftover.isdigit():
        leftovers.append(int(leftover))

    assert result["status"] == "ok", result
    assert platform_compat.pid_exists(int(leftover)), "the process the script started was stopped"


def test_past_the_held_limit_the_pipes_are_closed(unwrapped, leftovers, monkeypatch, caplog):
    monkeypatch.setattr(cron_script, "_HELD_PIPES", {object() for _ in range(MAX_HELD_READS)})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.cron_script"):
        result = run_command_sandboxed(
            "sleep 30 & echo $!",
            timeout=5,
            job_id="full",  # flake-ok: the run must reach its timeout
        )
    if result["output"].strip().isdigit():
        leftovers.append(int(result["output"]))

    assert result["status"] == "ok", result
    assert len(cron_script._HELD_PIPES) == MAX_HELD_READS
    assert f"closed ({MAX_HELD_READS} runs hold theirs)" in caplog.text


def test_a_process_holding_only_stderr_can_write_to_it_after_the_run(
    unwrapped, leftovers, tmp_path
):
    # The shell's exit ends stdout, which communicate() then closes; the subshell
    # keeps only stderr and writes to it once the run has returned and says so.
    go, wrote = tmp_path / "go", tmp_path / "wrote"
    late = (
        f"while [ ! -e {shlex.quote(str(go))} ]; do sleep 0.1; done; "
        f"echo late >&2; touch {shlex.quote(str(wrote))}; exec sleep 30"
    )
    result = run_command_sandboxed(
        f"({late}) >/dev/null & echo $!",
        timeout=5,  # flake-ok: the run must reach its timeout
        job_id="half",
    )
    leftover = result["output"].strip()
    if leftover.isdigit():
        leftovers.append(int(leftover))

    assert result == {"status": "ok", "output": f"{leftover}\n", "exit_code": 0}
    assert not wrote.exists(), "the subshell wrote before the run returned"
    go.touch()
    # Past the write only if it did not end the subshell with SIGPIPE.
    wait_until(wrote.exists, describe=lambda: "the subshell's write to the held stderr")
    assert platform_compat.pid_exists(int(leftover)), "the late write ended the process"


def test_a_held_read_keeps_no_reference_to_the_runs_popen(unwrapped, leftovers, monkeypatch):
    real = cron_script._output_of_an_exited_child
    runs: list[weakref.ref] = []

    def spy(proc, timed_out, job_id):
        runs.append(weakref.ref(proc))
        return real(proc, timed_out, job_id)

    monkeypatch.setattr(cron_script, "_output_of_an_exited_child", spy)
    result = run_command_sandboxed(
        "sleep 30 & echo $!", timeout=5, job_id="weak"  # flake-ok: the run must reach its timeout
    )
    leftover = result["output"].strip()
    if leftover.isdigit():
        leftovers.append(int(leftover))
    gc.collect()

    assert result["status"] == "ok", result
    assert len(cron_script._HELD_PIPES) == 1, "the pipes were not held"
    # A Popen kept by the held read would keep every chunk communicate() read.
    assert len(runs) == 1 and runs[0]() is None, "the held read keeps the run's Popen"


def test_the_poll_that_can_reap_the_child_runs_in_the_hold_that_reads_the_cancel(monkeypatch):
    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    wait_until(lambda: proc.poll() is not None, describe=lambda: f"the exit of pid {proc.pid}")
    real_poll = proc.poll
    locked: list[bool] = []

    def poll():
        locked.append(cron_script._PROCS_LOCK.locked())
        return real_poll()

    monkeypatch.setattr(proc, "poll", poll)
    timed_out = subprocess.TimeoutExpired(proc.args, 5)  # flake-ok: a value, not a wait
    cron_script._output_of_an_exited_child(proc, timed_out, "one-hold")
    # The read ends at the pipes' end of file, as the child has exited.
    wait_until(lambda: not cron_script._HELD_PIPES, describe=lambda: cron_script._HELD_PIPES)

    # A cancel let in between would find the leader reaped and its group gone.
    assert locked == [True], "the cancel check and the poll take the lock apart"


def test_a_run_whose_pipes_communicate_already_closed_is_not_taken_as_exited():
    proc = subprocess.Popen(
        [sys.executable, "-c", "print('out')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    # Reads both pipes to their end, which closes them, and reaps the child.
    try:
        proc.communicate(timeout=60)  # flake-ok: a deadline for a stalled child, not a wait
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    # What communicate()'s last wait() raises: no output on it.
    timed_out = subprocess.TimeoutExpired(proc.args, 5)  # flake-ok: a value, not a wait

    assert cron_script._output_of_an_exited_child(proc, timed_out, "closed") is None
    assert not cron_script._HELD_PIPES


def test_what_the_child_wrote_as_communicate_timed_out_is_kept():
    proc = subprocess.Popen(
        [sys.executable, "-c", "print('tail')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    # Written and exited after communicate() raised: the pipe still holds it.
    wait_until(lambda: proc.poll() is not None, describe=lambda: f"the exit of pid {proc.pid}")
    timed_out = subprocess.TimeoutExpired(  # flake-ok: a value, not a wait
        proc.args, 5, output=b"head\n"
    )

    assert cron_script._output_of_an_exited_child(proc, timed_out, "tail") == (b"head\ntail\n", b"")
    assert not cron_script._HELD_PIPES, "pipes at their end of file were held"


def test_an_undecodable_byte_neither_loses_the_result_nor_the_handoff(unwrapped, leftovers):
    result = run_command_sandboxed(
        "sleep 30 & echo $!; printf 'bad \\377\\n'",
        timeout=5,  # flake-ok: the run must reach its timeout
        job_id="bytes",
    )
    leftover = result["output"].split("\n")[0].strip()
    if leftover.isdigit():
        leftovers.append(int(leftover))

    assert result["status"] == "ok" and result["exit_code"] == 0, result
    assert "bad \ufffd" in result["output"], result
    assert len(cron_script._HELD_PIPES) == 1, "the pipes were not handed off"


def test_a_reader_that_cannot_start_gives_its_slot_back(unwrapped, leftovers, caplog):
    def no_thread(self):
        raise RuntimeError("can't start new thread")

    with (
        patch("threading.Thread.start", no_thread),
        caplog.at_level(logging.WARNING, logger="kiro_crew.cron_script"),
    ):
        result = run_command_sandboxed(
            "sleep 30 & echo $!",
            timeout=5,  # flake-ok: the run must reach its timeout
            job_id="nothread",
        )
    if result["output"].strip().isdigit():
        leftovers.append(int(result["output"]))

    assert result["status"] == "ok", result
    assert not cron_script._HELD_PIPES, "a failed start kept its slot"
    assert "closed (no thread could start to read them)" in caplog.text
