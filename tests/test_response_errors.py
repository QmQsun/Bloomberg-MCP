"""Response-level errors must raise, never silently become empty results.

When Bloomberg rejects an entire request with a responseError (e.g. a
LIMIT/WORKFLOW_REVIEW_NEEDED hold, code -4002), the parsers used to log it
and return [] — so tools reported empty data indistinguishable from "no
data". Every parser now raises BloombergResponseError; the daily capacity
case (-4001) keeps its dedicated subclass.
"""

import pytest

from bloomberg_mcp.core.responses import (
    BloombergCapacityError,
    BloombergResponseError,
    parse_field_info_response,
    parse_field_search_response,
    parse_historical_data_response,
    parse_instrument_search_response,
    parse_intraday_bar_response,
    parse_intraday_tick_response,
    parse_reference_data_response,
    parse_study_response,
)

# A real responseError payload as returned by the refdata service during a
# usage-review hold — the exact shape the parsers must not swallow.
WORKFLOW_HOLD = {
    "source": "rsfrdsvc1",
    "code": -4002,
    "category": "LIMIT",
    "message": "Workflow review needed. [nid:24196] ",
    "subcategory": "WORKFLOW_REVIEW_NEEDED",
}

DAILY_CAPACITY = {
    "source": "rsfrdsvc1",
    "code": -4001,
    "category": "LIMIT",
    "message": "Daily capacity reached.",
    "subcategory": "DAILY_CAPACITY_REACHED",
}


class FakeElement:
    def __init__(self, payload):
        self._payload = payload

    def toPy(self):
        return self._payload


class FakeMessage:
    """Just enough blpapi.Message for the error-path of every parser:
    hasElement/getElement for the Name-based parsers, toPy for the rest."""

    def __init__(self, payload):
        self._payload = payload

    def hasElement(self, name):
        return str(name) in self._payload

    def getElement(self, name):
        return FakeElement(self._payload[str(name)])

    def toPy(self):
        return self._payload


NAME_BASED_PARSERS = [parse_reference_data_response, parse_historical_data_response]
TOPY_BASED_PARSERS = [
    parse_intraday_bar_response,
    parse_intraday_tick_response,
    parse_instrument_search_response,
    parse_field_search_response,
    parse_field_info_response,
    parse_study_response,
]


@pytest.mark.parametrize("parser", NAME_BASED_PARSERS + TOPY_BASED_PARSERS)
def test_response_error_raises_not_empty(parser):
    msg = FakeMessage({"responseError": WORKFLOW_HOLD})
    with pytest.raises(BloombergResponseError) as excinfo:
        parser(msg)
    exc = excinfo.value
    assert exc.code == -4002
    assert exc.category == "LIMIT"
    assert exc.subcategory == "WORKFLOW_REVIEW_NEEDED"
    assert "nid:24196" in str(exc)
    # A hold is not the daily capacity case — the circuit breaker must not
    # treat it as one.
    assert not isinstance(exc, BloombergCapacityError)


@pytest.mark.parametrize("parser", NAME_BASED_PARSERS)
def test_daily_capacity_still_raises_capacity_error(parser):
    msg = FakeMessage({"responseError": DAILY_CAPACITY})
    with pytest.raises(BloombergCapacityError) as excinfo:
        parser(msg)
    assert excinfo.value.code == -4001


def test_capacity_error_is_a_response_error():
    # Callers catching the base class also catch capacity; the -4001 special
    # cases (circuit breaker slam-open, batch stamping) still isinstance-match.
    assert issubclass(BloombergCapacityError, BloombergResponseError)


def test_capacity_error_constructible_with_message_only():
    # Preserved contract: existing code and tests raise it with a bare string.
    exc = BloombergCapacityError("Daily capacity reached")
    assert str(exc) == "Daily capacity reached"
    assert exc.code is None


def _patch_session(monkeypatch, reference_tools):
    from unittest.mock import Mock

    monkeypatch.setattr(
        reference_tools.BloombergSession, "get_instance", Mock(return_value=Mock())
    )


def _raise_hold(*args, **kwargs):
    raise BloombergResponseError(
        "Bloomberg responseError [LIMIT/WORKFLOW_REVIEW_NEEDED, code -4002]: "
        "Workflow review needed. [nid:24196]",
        code=-4002, category="LIMIT", subcategory="WORKFLOW_REVIEW_NEEDED",
    )


def test_bdp_batching_stamps_remaining_securities_on_response_error(monkeypatch):
    from bloomberg_mcp.tools import reference as reference_tools

    _patch_session(monkeypatch, reference_tools)
    monkeypatch.setattr(reference_tools, "_send_bdp_batch", _raise_hold)

    securities = [f"S{i} US Equity" for i in range(reference_tools.BATCH_SIZE + 1)]
    results = reference_tools.get_reference_data(securities, ["PX_LAST"])

    assert len(results) == len(securities)
    assert all("nid:24196" in r.errors[0] for r in results)


def test_bdp_single_batch_propagates_response_error(monkeypatch):
    from bloomberg_mcp.tools import reference as reference_tools

    _patch_session(monkeypatch, reference_tools)
    monkeypatch.setattr(reference_tools, "_send_bdp_batch", _raise_hold)

    with pytest.raises(BloombergResponseError):
        reference_tools.get_reference_data(["AAPL US Equity"], ["PX_LAST"])
