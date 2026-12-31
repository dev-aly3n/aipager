"""An "is it alive" check by number never says yes for a group's number and
never raises for a number the system cannot have."""

import os

import pytest

from aipager import claude_jobs
from aipager.miniapp import tunnel_state


@pytest.mark.parametrize("check", [tunnel_state._daemon_alive, claude_jobs._pid_alive])
@pytest.mark.parametrize("pid", [0, -1, -12345, 1 << 31, 3_000_000_000, 1 << 64, "1", None])
def test_no_process_number_is_no_process(check, pid):
    assert check(pid) is False


@pytest.mark.parametrize("check", [tunnel_state._daemon_alive, claude_jobs._pid_alive])
def test_a_running_process_is_alive(check):
    assert check(os.getpid()) is True
