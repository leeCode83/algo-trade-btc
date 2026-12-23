"""Exchange order tracking for the Testnet chaser (todo 7.2).

The ``create_order`` send response carries no exchange order id, so the exchange
``order_index`` must be resolved from the signed ``client_order_index`` via
``OrderApi.account_orders``, and status polled from the active/inactive order
lists. Status vocabulary comes from the exchange: an order on the active list is
open, ``filled`` is filled, and every ``canceled*`` variant (one L) is cancelled.
Unknown orders raise instead of guessing ``open`` so callers never skip a cancel.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter, wait_for_slot
from algo_trade_btc.live.testnet_broker import (
    STATUS_CANCELLED,
    STATUS_FILLED,
    STATUS_OPEN,
)

RESOLVE_ATTEMPTS = 5
RESOLVE_RETRY_DELAY_S = 1.0
INACTIVE_ORDER_PAGE_LIMIT = 100


def normalize_auth_token(raw: Any) -> str:
    """Flatten the SDK's ``(token, ..., err)`` tuple into the auth string."""
    if isinstance(raw, tuple):
        error = raw[-1]
        if error is not None:
            raise RuntimeError(f"create_auth_token_with_expiry failed: {error}")
        raw = raw[0]
    token = str(raw or "")
    if not token:
        raise RuntimeError("create_auth_token_with_expiry returned an empty token")
    return token


class AccountOrderTracker:
    """Resolve exchange order ids and poll order status on Lighter Testnet."""

    def __init__(
        self,
        *,
        order_api: Any,
        auth_token_fn: Callable[[], str],
        account_index: int,
        rate_limiter: SlidingWindowRateLimiter,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._order_api = order_api
        self._auth_token_fn = auth_token_fn
        self._account_index = account_index
        self._rate_limiter = rate_limiter
        self._sleep_fn = sleep_fn or asyncio.sleep

    def _auth(self) -> str:
        # lighter-sdk 1.3.2 create_auth_token_with_expiry returns (token, ..., err);
        # callers must never put the raw tuple on the wire as a header.
        return normalize_auth_token(self._auth_token_fn())

    async def _fetch(self, call: Awaitable[Any]) -> list[Any]:
        await wait_for_slot(self._rate_limiter, self._sleep_fn)
        response = await call
        return list(getattr(response, "orders", None) or [])

    async def status(self, order_index: int) -> str:
        """Return ``open`` | ``filled`` | ``cancelled`` for one exchange order id."""
        auth = self._auth()
        active = await self._fetch(
            self._order_api.account_active_orders(
                authorization=auth, account_index=self._account_index
            )
        )
        if any(int(order.order_index) == order_index for order in active):
            return STATUS_OPEN

        inactive = await self._fetch(
            self._order_api.account_inactive_orders(
                authorization=auth,
                account_index=self._account_index,
                limit=INACTIVE_ORDER_PAGE_LIMIT,
            )
        )
        match = next(
            (order for order in inactive if int(order.order_index) == order_index), None
        )
        if match is None:
            raise RuntimeError(
                f"order_index={order_index} not found in active or inactive orders "
                f"(account_index={self._account_index})"
            )
        status = str(match.status)
        if status == "filled":
            return STATUS_FILLED
        if status.startswith("canceled"):
            return STATUS_CANCELLED
        raise RuntimeError(f"unknown order status {status!r} for order_index={order_index}")

    async def order_index(self, client_order_index: int) -> int:
        """Resolve the exchange ``order_index`` for a signed client order index.

        Fresh orders take a moment to register, so the lookup retries with a fixed
        delay before failing loudly (the chaser must never cancel a wrong id).
        """
        for attempt in range(1, RESOLVE_ATTEMPTS + 1):
            auth = self._auth()
            orders = await self._fetch(
                self._order_api.account_orders(
                    authorization=auth,
                    client_order_indexes=str(client_order_index),
                    account_index=self._account_index,
                )
            )
            match = next(
                (
                    order
                    for order in orders
                    if int(order.client_order_index) == client_order_index
                ),
                None,
            )
            if match is not None:
                return int(match.order_index)
            if attempt < RESOLVE_ATTEMPTS:
                await self._sleep_fn(RESOLVE_RETRY_DELAY_S)
        raise RuntimeError(
            f"client_order_index={client_order_index} never appeared in account_orders "
            f"after {RESOLVE_ATTEMPTS} attempts (account_index={self._account_index})"
        )
