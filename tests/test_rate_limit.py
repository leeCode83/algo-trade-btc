"""Offline unit tests for the sliding-window REST rate limiter (todo 7.1)."""

import pytest

from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter


def test_admits_up_to_budget_within_window():
    clock = {"t": 0.0}
    limiter = SlidingWindowRateLimiter(
        max_requests=3, window_seconds=60.0, now_fn=lambda: clock["t"]
    )

    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is False


def test_admits_again_once_events_expire():
    clock = {"t": 0.0}
    limiter = SlidingWindowRateLimiter(
        max_requests=2, window_seconds=60.0, now_fn=lambda: clock["t"]
    )

    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is False

    clock["t"] = 59.9  # still inside the 60s window relative to the first call
    assert limiter.try_acquire() is False

    clock["t"] = 60.0  # first call has now left the window
    assert limiter.try_acquire() is True


def test_seconds_until_slot_reports_waiting_time():
    clock = {"t": 0.0}
    limiter = SlidingWindowRateLimiter(
        max_requests=1, window_seconds=45.0, now_fn=lambda: clock["t"]
    )

    assert limiter.seconds_until_slot() == 0.0
    limiter.try_acquire()
    assert limiter.seconds_until_slot() == pytest.approx(45.0)

    clock["t"] = 30.0
    assert limiter.seconds_until_slot() == pytest.approx(15.0)


def test_invalid_construction_rejected():
    with pytest.raises(ValueError, match="max_requests"):
        SlidingWindowRateLimiter(max_requests=0, window_seconds=60.0)
    with pytest.raises(ValueError, match="window_seconds"):
        SlidingWindowRateLimiter(max_requests=5, window_seconds=0.0)


def test_window_count_prunes_expired_entries():
    clock = {"t": 0.0}
    limiter = SlidingWindowRateLimiter(
        max_requests=3, window_seconds=60.0, now_fn=lambda: clock["t"]
    )

    limiter.try_acquire()
    clock["t"] = 120.0  # first call is long expired
    assert limiter.window_count() == 0


def test_calls_made_counts_total_acquisitions():
    clock = {"t": 0.0}
    limiter = SlidingWindowRateLimiter(
        max_requests=2, window_seconds=60.0, now_fn=lambda: clock["t"]
    )

    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is False  # rejected calls are not counted
    assert limiter.calls_made == 2

    clock["t"] = 60.0
    limiter.try_acquire()
    assert limiter.calls_made == 3
