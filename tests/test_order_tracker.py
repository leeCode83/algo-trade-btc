"""Offline unit tests for exchange order tracking by client_order_index (todo 7.2)."""

import asyncio
from types import SimpleNamespace

import pytest

from algo_trade_btc.live.order_tracker import RESOLVE_ATTEMPTS, AccountOrderTracker
from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter

AUTH = "auth-token"


class FakeOrderApi:
    """Stand-in for lighter.OrderApi with SDK-shaped Orders responses."""

    def __init__(self, *, active=(), inactive=(), by_client=()):
        self._active = list(active)
        self._inactive = list(inactive)
        self._by_client = list(by_client)
        self.active_calls: list[dict] = []
        self.inactive_calls: list[dict] = []
        self.by_client_calls: list[dict] = []

    async def account_active_orders(self, **kwargs):
        self.active_calls.append(dict(kwargs))
        return SimpleNamespace(orders=list(self._active))

    async def account_inactive_orders(self, **kwargs):
        self.inactive_calls.append(dict(kwargs))
        return SimpleNamespace(orders=list(self._inactive))

    async def account_orders(self, **kwargs):
        self.by_client_calls.append(dict(kwargs))
        return SimpleNamespace(orders=list(self._by_client))


class CountingLimiter:
    """Always admits but counts acquires (window is large enough for tests)."""

    def __init__(self):
        self._inner = SlidingWindowRateLimiter(max_requests=1000, window_seconds=60.0)
        self.acquires = 0

    def try_acquire(self) -> bool:
        admitted = self._inner.try_acquire()
        if admitted:
            self.acquires += 1
        return admitted

    def seconds_until_slot(self) -> float:
        return self._inner.seconds_until_slot()


def _order(**overrides) -> SimpleNamespace:
    fields = dict(order_index=9001, client_order_index=1770000000001, status="open")
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _tracker(
    api: FakeOrderApi,
    *,
    limiter: CountingLimiter | None = None,
    sleeps: list | None = None,
):
    limiter = limiter if limiter is not None else CountingLimiter()
    sleeps = sleeps if sleeps is not None else []

    async def sleep_fn(seconds: float) -> None:
        sleeps.append(seconds)

    tracker = AccountOrderTracker(
        order_api=api,
        auth_token_fn=lambda: AUTH,
        account_index=42,
        rate_limiter=limiter,
        sleep_fn=sleep_fn,
    )
    return tracker, limiter, sleeps


def test_status_reports_open_for_active_order():
    api = FakeOrderApi(active=[_order()])
    tracker, _, _ = _tracker(api)

    assert asyncio.run(tracker.status(9001)) == "open"


def test_status_reports_filled_from_inactive_orders():
    api = FakeOrderApi(inactive=[_order(status="filled")])
    tracker, _, _ = _tracker(api)

    assert asyncio.run(tracker.status(9001)) == "filled"


def test_status_maps_exchange_canceled_variants_to_cancelled():
    api = FakeOrderApi(inactive=[_order(status="canceled-post-only")])
    tracker, _, _ = _tracker(api)

    assert asyncio.run(tracker.status(9001)) == "cancelled"


def test_status_unknown_order_raises_instead_of_guessing_open():
    api = FakeOrderApi()
    tracker, _, _ = _tracker(api)

    with pytest.raises(RuntimeError, match="order_index=9001"):
        asyncio.run(tracker.status(9001))


def test_order_index_resolves_exchange_id_from_client_order_index():
    api = FakeOrderApi(by_client=[_order(order_index=9001, client_order_index=1770000000001)])
    tracker, _, _ = _tracker(api)

    assert asyncio.run(tracker.order_index(1770000000001)) == 9001


def test_order_index_retries_then_fails_loudly_when_never_registered():
    api = FakeOrderApi()  # order never appears
    tracker, _, sleeps = _tracker(api)

    with pytest.raises(RuntimeError, match="1770000000001"):
        asyncio.run(tracker.order_index(1770000000001))

    assert len(api.by_client_calls) == RESOLVE_ATTEMPTS
    assert len(sleeps) == RESOLVE_ATTEMPTS - 1  # no sleep after the last attempt


def test_every_rest_call_consumes_one_rate_limiter_slot():
    api = FakeOrderApi(inactive=[_order(status="filled")])  # 2 REST calls
    tracker, limiter, _ = _tracker(api)

    status = asyncio.run(tracker.status(9001))

    assert status == "filled"
    assert limiter.acquires == len(api.active_calls) + len(api.inactive_calls) == 2


def test_auth_token_tuple_from_the_sdk_is_normalized():
    api = FakeOrderApi(active=[_order()])

    async def sleep_fn(seconds: float) -> None:
        pass

    tracker = AccountOrderTracker(
        order_api=api,
        auth_token_fn=lambda: ("tuple-auth-token", None),  # SDK tuple shape
        account_index=42,
        rate_limiter=CountingLimiter(),
        sleep_fn=sleep_fn,
    )

    assert asyncio.run(tracker.status(9001)) == "open"
    assert api.active_calls[0]["authorization"] == "tuple-auth-token"


def test_auth_token_error_tuple_raises_instead_of_passing_none():
    api = FakeOrderApi(active=[_order()])

    async def sleep_fn(seconds: float) -> None:
        pass

    tracker = AccountOrderTracker(
        order_api=api,
        auth_token_fn=lambda: (None, None, None, "signer exploded"),
        account_index=42,
        rate_limiter=CountingLimiter(),
        sleep_fn=sleep_fn,
    )

    with pytest.raises(RuntimeError, match="signer exploded"):
        asyncio.run(tracker.status(9001))
    assert api.active_calls == []
