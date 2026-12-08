"""parse_usage_answer: every answer shape Claude Code may give (design.md
success criteria 5 and 6, entrypoints.md parse rules)."""

from __future__ import annotations

import math

import pytest

from aipager.usage_refresh import parse_usage_answer

RID = "aipager-usage-0123456789abcdef"
RESET = "2030-01-01T00:00:00Z"
RESET_TS = 1893456000


def msg(body, *, subtype="success", rid=RID, mtype="control_response"):
    response = {"subtype": subtype, "request_id": rid}
    if subtype == "error":
        response["error"] = "Unsupported control request subtype: get_usage"
    else:
        response["response"] = body
    return {"type": mtype, "response": response}


def limits(**windows):
    return {"rate_limits_available": True, "subscription_type": "max", "rate_limits": windows}


def win(pct=42, resets=RESET):
    return {"utilization": pct, "resets_at": resets}


# ---- not the answer ----------------------------------------------------------------

def test_another_message_type_is_not_the_answer():
    assert parse_usage_answer(msg(limits(five_hour=win()), mtype="assistant"), RID) is None


def test_another_request_id_is_not_the_answer():
    assert parse_usage_answer(msg(limits(five_hour=win()), rid="other"), RID) is None


def test_a_response_without_a_request_id_is_not_the_answer():
    assert parse_usage_answer({"type": "control_response", "response": {
        "subtype": "success", "response": limits(five_hour=win())}}, RID) is None


def test_a_control_response_without_a_body_is_not_the_answer():
    assert parse_usage_answer({"type": "control_response"}, RID) is None


def test_a_control_request_is_not_the_answer():
    assert parse_usage_answer({"type": "control_request", "request_id": RID,
                               "request": {"subtype": "get_usage"}}, RID) is None


# ---- statuses ------------------------------------------------------------------------

def test_an_error_reply_is_unsupported():
    assert parse_usage_answer(msg(None, subtype="error"), RID).status == "unsupported"


def test_rate_limits_unavailable_is_unavailable():
    body = {"rate_limits_available": False, "subscription_type": None, "rate_limits": None}
    assert parse_usage_answer(msg(body), RID).status == "unavailable"


def test_null_rate_limits_is_failed():
    body = {"rate_limits_available": True, "rate_limits": None}
    assert parse_usage_answer(msg(body), RID).status == "failed"


def test_null_rate_limits_reason_is_no_windows():
    body = {"rate_limits_available": True, "rate_limits": None}
    assert parse_usage_answer(msg(body), RID).reason == "no_windows"


def test_missing_rate_limits_is_failed_no_windows():
    r = parse_usage_answer(msg({"rate_limits_available": True}), RID)
    assert (r.status, r.reason) == ("failed", "no_windows")


def test_rate_limits_as_a_list_is_failed_no_windows():
    body = {"rate_limits_available": True, "rate_limits": []}
    r = parse_usage_answer(msg(body), RID)
    assert (r.status, r.reason) == ("failed", "no_windows")


def test_only_other_windows_is_failed_no_windows():
    r = parse_usage_answer(msg(limits(seven_day_opus=win(), extra_usage=win())), RID)
    assert (r.status, r.reason) == ("failed", "no_windows")


def test_a_body_that_is_not_a_dict_is_failed():
    assert parse_usage_answer(msg("nonsense"), RID).status == "failed"


def test_both_windows_is_ok():
    assert parse_usage_answer(msg(limits(five_hour=win(), seven_day=win(61))),
                              RID).status == "ok"


def test_both_windows_are_kept():
    r = parse_usage_answer(msg(limits(five_hour=win(), seven_day=win(61))), RID)
    assert set(r.windows) == {"five_hour", "seven_day"}


def test_one_window_alone_is_ok():
    r = parse_usage_answer(msg(limits(seven_day=win(61))), RID)
    assert set(r.windows) == {"seven_day"}


def test_other_windows_are_ignored():
    r = parse_usage_answer(msg(limits(five_hour=win(), seven_day_opus=win(10),
                                      seven_day_sonnet=win(11), seven_day_oauth_apps=win(12),
                                      extra_usage=win(13))), RID)
    assert set(r.windows) == {"five_hour"}


def test_a_null_window_is_dropped():
    r = parse_usage_answer(msg(limits(five_hour=None, seven_day=win(61))), RID)
    assert set(r.windows) == {"seven_day"}


def test_parse_leaves_the_key_empty():
    assert parse_usage_answer(msg(limits(five_hour=win())), RID).key == ""


def test_ok_has_no_reason_requirement_but_windows():
    assert parse_usage_answer(msg(limits(five_hour=win())), RID).windows is not None


def test_unavailable_has_no_windows():
    body = {"rate_limits_available": False, "rate_limits": None}
    assert parse_usage_answer(msg(body), RID).windows is None


# ---- utilization ---------------------------------------------------------------------

def _pct(value):
    r = parse_usage_answer(msg(limits(five_hour=win(value), seven_day=win(61))), RID)
    w = r.windows.get("five_hour")
    return None if w is None else w.pct


@pytest.mark.parametrize("value,expect", [
    pytest.param(0, 0.0, id="zero"),
    pytest.param(0.5, 0.5, id="fraction"),
    pytest.param(42, 42.0, id="int"),
    pytest.param(100, 100.0, id="hundred"),
    pytest.param(999.9, 999.9, id="just-under-1000"),
    pytest.param(1000, 1000.0, id="1000"),
])
def test_a_valid_utilization_is_kept_as_percent(value, expect):
    assert _pct(value) == expect


def test_a_kept_utilization_is_a_float():
    assert isinstance(_pct(42), float)


@pytest.mark.parametrize("value", [
    pytest.param(-0.001, id="just-below-zero"),
    pytest.param(-1, id="negative"),
    pytest.param(1000.001, id="just-over-1000"),
    pytest.param(math.inf, id="inf"),
    pytest.param(math.nan, id="nan"),
    pytest.param(True, id="bool-true"),
    pytest.param(False, id="bool-false"),
    pytest.param("42", id="string"),
    pytest.param(None, id="null"),
    pytest.param([42], id="list"),
])
def test_an_invalid_utilization_drops_the_window(value):
    assert _pct(value) is None


def test_a_window_without_utilization_is_dropped():
    r = parse_usage_answer(msg(limits(five_hour={"resets_at": RESET}, seven_day=win())), RID)
    assert "five_hour" not in r.windows


# ---- resets_at -------------------------------------------------------------------------

def _reset(value):
    r = parse_usage_answer(msg(limits(five_hour=win(42, value), seven_day=win())), RID)
    w = r.windows.get("five_hour")
    return None if w is None else w.resets_at


@pytest.mark.parametrize("value", [
    pytest.param("2030-01-01T00:00:00Z", id="z"),
    pytest.param("2030-01-01T00:00:00+00:00", id="utc-offset"),
    pytest.param("2030-01-01T01:00:00+01:00", id="plus-one"),
    pytest.param("2029-12-31T19:00:00-05:00", id="minus-five"),
    pytest.param("2030-01-01T00:00:00", id="naive-is-utc"),
    pytest.param("2030-01-01T00:00:00.000Z", id="millis"),
    pytest.param("2030-01-01T00:00:00.400000+00:00", id="micros"),
])
def test_an_iso_reset_becomes_unix_seconds(value):
    assert _reset(value) == RESET_TS


def test_a_reset_is_an_int():
    assert isinstance(_reset(RESET), int)


@pytest.mark.parametrize("value", [
    pytest.param("2001-09-09T01:46:40Z", id="ts-min"),
    pytest.param("2096-10-02T07:06:40Z", id="ts-max"),
])
def test_a_reset_on_the_bounds_is_kept(value):
    assert _reset(value) is not None


@pytest.mark.parametrize("value", [
    pytest.param("2001-09-09T01:46:39Z", id="just-below-min"),
    pytest.param("2096-10-02T07:06:41Z", id="just-above-max"),
    pytest.param("1970-01-01T00:00:00Z", id="epoch"),
    pytest.param("not a date", id="garbage"),
    pytest.param("", id="empty"),
    pytest.param(1893456000, id="number-not-string"),
    pytest.param(None, id="null"),
    pytest.param(True, id="bool"),
])
def test_an_invalid_reset_drops_the_window(value):
    assert _reset(value) is None


def test_a_window_without_reset_is_dropped():
    r = parse_usage_answer(msg(limits(five_hour={"utilization": 42}, seven_day=win())), RID)
    assert "five_hour" not in r.windows
