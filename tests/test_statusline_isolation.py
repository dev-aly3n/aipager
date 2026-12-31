"""conftest's ``_isolate_status_line_files`` keeps every test off the real
``/tmp/claude-status-*.json`` files live sessions write. Kept apart from
test_statusline_file.py, which pins its own dir on top, so this checks
conftest alone. Reads and writes nothing."""

from aipager import statusline_file


def test_conftest_points_status_line_reads_away_from_real_tmp(tmp_path):
    assert statusline_file.STATUS_DIR != "/tmp"
    path = statusline_file.status_file_path("claude-x")
    assert not str(path).startswith("/tmp/claude-status-")
    assert path.parent.is_relative_to(tmp_path)


def test_conftest_points_the_status_lines_datagrams_away_from_the_daemon(tmp_path):
    """conftest's ``_isolate_problem_report_sends`` aims the status line's
    datagrams at a tmp path: ``statusline_notify`` asks no test guard of
    its own, so without it a test would send to the live daemon's socket
    (roadmap 8.172)."""
    from aipager._test_guard import _live_control_sockets
    from aipager.dtach import statusline_notify
    path = statusline_notify.SOCKET_PATH
    assert path not in _live_control_sockets()
    assert path == str(tmp_path / "no-daemon-reports.sock")
