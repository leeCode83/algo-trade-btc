"""Offline unit tests for the Lighter testnet broker (todo 7.2-7.3)."""

import asyncio
from collections.abc import Callable
from decimal import Decimal
from types import SimpleNamespace

import pytest

from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.execution.scaling import scale_price, scale_size
from algo_trade_btc.live.config import ChaserConfig, LiveConfig
from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter
from algo_trade_btc.live.testnet_broker import (
    ChaserExhausted,
    ChaserTimeout,
    TestnetBroker,
)
from algo_trade_btc.live.types import OpenPosition, OrderIntent

ENTRY = 100_000.0
STOP = 99_000.0
TAKE = 101_000.0


def make_spec() -> MarketSpec:
    return MarketSpec(
        symbol="BTC-PERP",
        market_id=4,
        price_decimals=1,
        size_decimals=3,
        price_step=Decimal("0.1"),
        amount_step=Decimal("0.001"),
        min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("10"),
        market_type="perp",
        status="active",
    )


def make_intent(side: str = "LONG") -> OrderIntent:
    stop = STOP if side == "LONG" else TAKE
    take = TAKE if side == "LONG" else STOP
    return OrderIntent(
        side=side,
        entry_price=ENTRY,
        stop_loss=stop,
        take_profit=take,
        breakeven_trigger_price=ENTRY,
        r_distance=abs(ENTRY - stop),
        max_hold_minutes=30,
        size_base=0.002,
        leverage=3,
        created_at_ms=1_000,
    )


def make_position(side: str = "LONG", **overrides) -> OpenPosition:
    fields = dict(
        side=side,
        entry_price=ENTRY,
        size_base=0.002,
        leverage=3,
        stop_loss=STOP if side == "LONG" else TAKE,
        take_profit=TAKE if side == "LONG" else STOP,
        breakeven_trigger_price=ENTRY,
        r_distance=abs(ENTRY - STOP),
        entry_time_ms=1_000,
        max_hold_minutes=30,
        liquidation_price=STOP * 0.5,
    )
    fields.update(overrides)
    return OpenPosition(**fields)


class Recorder:
    """Injected broker clock (epoch ms) plus a sleep recorder."""

    def __init__(self) -> None:
        self.now_ms = 0
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now_ms += int(seconds * 1000)

    def now(self) -> int:
        return self.now_ms


class CountingLimiter:
    """Wraps the real limiter and counts admitted slots.

    ``prefill`` fills the window before the broker runs, so tests can simulate an
    exhausted limiter without polluting the acquire count.
    """

    def __init__(
        self,
        *,
        max_requests: int = 45,
        now_fn: Callable[[], float] | None = None,
        prefill: int = 0,
    ) -> None:
        self._inner = SlidingWindowRateLimiter(
            max_requests=max_requests, window_seconds=60.0, now_fn=now_fn
        )
        for _ in range(prefill):
            assert self._inner.try_acquire() is True
        self.acquires = 0

    def try_acquire(self) -> bool:
        admitted = self._inner.try_acquire()
        if admitted:
            self.acquires += 1
        return admitted

    def seconds_until_slot(self) -> float:
        return self._inner.seconds_until_slot()


class FakeSigner:
    """Mimics lighter.SignerClient's confirmed create/cancel contract offline.

    Mirrored shapes: success -> (tx, RespSendTx-like, None); failure -> (None, None,
    error_string). RespSendTx carries code/message/tx_hash only — no order index —
    exactly like the real SDK, so the broker must resolve ids via resolve_order_index_fn.
    """

    def __init__(self, *, cancel_error: str | None = None) -> None:
        self.create_calls: list[dict] = []
        self.cancel_calls: list[int] = []
        self._cancel_error = cancel_error

    def _fake_response(self) -> SimpleNamespace:
        return SimpleNamespace(
            code=200,
            message=None,
            tx_hash="0xfake",
            predicted_execution_time_ms=10,
            volume_quota_remaining=45,
            additional_properties={},
        )

    async def create_order(self, **kwargs):
        self.create_calls.append(dict(kwargs))
        tx = SimpleNamespace(
            order_book_index=kwargs.get("market_index"), price=kwargs.get("price")
        )
        return tx, self._fake_response(), None

    async def cancel_order(self, market_index=None, order_index=None, **kwargs):
        self.cancel_calls.append(order_index)
        if self._cancel_error is not None:
            return None, None, self._cancel_error
        return SimpleNamespace(), self._fake_response(), None


def signer_call_count(fake: FakeSigner) -> int:
    return len(fake.create_calls) + len(fake.cancel_calls)


def make_broker(
    *,
    signer: FakeSigner | None = None,
    limiter: CountingLimiter | None = None,
    recorder: Recorder | None = None,
    sleep_fn=None,
    status_fn=None,
    mid_fn=None,
    resolve_fn=None,
    chaser_overrides: dict | None = None,
):
    signer = signer if signer is not None else FakeSigner()
    recorder = recorder if recorder is not None else Recorder()
    limiter = limiter if limiter is not None else CountingLimiter()
    if resolve_fn is None:
        counter = {"n": 4241}

        async def resolve_fn(client_order_index):
            counter["n"] += 1
            return counter["n"]

    chaser_kwargs = {"timeout_minutes": 30.0}
    chaser_kwargs.update(chaser_overrides or {})
    config = LiveConfig(chaser=ChaserConfig(**chaser_kwargs))
    broker = TestnetBroker(
        signer=signer,
        market_spec=make_spec(),
        rate_limiter=limiter,
        config=config,
        now_fn=recorder.now,
        sleep_fn=sleep_fn if sleep_fn is not None else recorder.sleep,
        order_status_fn=status_fn,
        mid_price_fn=mid_fn,
        resolve_order_index_fn=resolve_fn,
    )
    return broker, signer, limiter, recorder


def test_entry_placement_sends_post_only_limit_order_long():
    async def filled(order_index):
        return "filled"

    broker, fake, limiter, _ = make_broker(status_fn=filled, mid_fn=None)
    spec = make_spec()

    order_index = asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert len(fake.create_calls) == 1
    call = fake.create_calls[0]
    assert call["market_index"] == spec.market_id
    assert call["order_type"] == 0  # ORDER_TYPE_LIMIT
    assert call["time_in_force"] == 2  # ORDER_TIME_IN_FORCE_POST_ONLY
    assert call["reduce_only"] is False
    assert call["is_ask"] is False  # LONG entry buys
    assert call["trigger_price"] == 0  # NIL_TRIGGER_PRICE
    assert call["price"] == scale_price(ENTRY, spec) == 1_000_000
    assert call["base_amount"] == scale_size(0.002, spec) == 2
    assert isinstance(call["client_order_index"], int) and call["client_order_index"] >= 1
    assert order_index == 4242  # extracted defensively from the fake SDK-shaped response
    assert broker.stats["orders_placed"] == 1
    assert broker.stats["replaces"] == 0
    assert limiter.acquires == signer_call_count(fake) == 1


def test_entry_placement_sends_post_only_limit_order_short():
    async def filled(order_index):
        return "filled"

    broker, fake, limiter, _ = make_broker(status_fn=filled, mid_fn=None)
    spec = make_spec()

    order_index = asyncio.run(broker.submit_entry_chase(make_intent("SHORT")))

    call = fake.create_calls[0]
    assert call["is_ask"] is True  # SHORT entry sells
    assert call["order_type"] == 0
    assert call["time_in_force"] == 2
    assert call["reduce_only"] is False
    assert call["price"] == scale_price(ENTRY, spec)
    assert order_index == 4242
    assert limiter.acquires == signer_call_count(fake) == 1


def test_immediate_fill_returns_order_index_without_replaces():
    seen = []

    async def status_fn(order_index):
        seen.append(order_index)
        return "filled"

    broker, fake, limiter, recorder = make_broker(status_fn=status_fn, mid_fn=None)

    order_index = asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert order_index == 4242
    assert seen == [4242]
    assert broker.stats["replaces"] == 0
    assert broker.stats["orders_placed"] == 1
    assert fake.cancel_calls == []
    assert recorder.sleeps == [5.0]  # exactly one replace_delay_s wait before first poll
    assert limiter.acquires == signer_call_count(fake) == 1


def test_status_poll_error_cancels_the_live_order_then_reraises():
    polls = {"n": 0}

    async def status_fn(order_index):
        polls["n"] += 1
        if polls["n"] == 1:
            return "open"
        raise RuntimeError("REST explode during reconcile")

    async def mid_fn():
        return ENTRY

    broker, fake, limiter, _ = make_broker(status_fn=status_fn, mid_fn=mid_fn)

    with pytest.raises(RuntimeError, match="REST explode"):
        asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert fake.cancel_calls == [4242]  # no order left hanging without a watcher
    assert limiter.acquires == signer_call_count(fake) == 2


def test_mid_price_error_cancels_the_live_order_then_reraises():
    polls = {"n": 0}

    async def status_fn(order_index):
        polls["n"] += 1
        return "open"

    async def mid_fn():
        raise RuntimeError("stream mid unavailable")

    broker, fake, limiter, _ = make_broker(status_fn=status_fn, mid_fn=mid_fn)

    with pytest.raises(RuntimeError, match="stream mid unavailable"):
        asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert fake.cancel_calls == [4242]
    assert limiter.acquires == signer_call_count(fake) == 2


def test_client_order_indexes_seed_from_wall_clock_and_survive_restart():
    async def filled(order_index):
        return "filled"

    recorder_a = Recorder()
    recorder_a.now_ms = 1_000_000
    broker_a, fake_a, _, _ = make_broker(status_fn=filled, recorder=recorder_a)
    asyncio.run(broker_a.submit_entry_chase(make_intent("LONG")))
    id_a1 = fake_a.create_calls[0]["client_order_index"]
    asyncio.run(broker_a.submit_entry_chase(make_intent("LONG")))
    id_a2 = fake_a.create_calls[1]["client_order_index"]

    # Restarted process (session B) starts at a later wall clock.
    recorder_b = Recorder()
    recorder_b.now_ms = 2_000_000
    broker_b, fake_b, _, _ = make_broker(status_fn=filled, recorder=recorder_b)
    asyncio.run(broker_b.submit_entry_chase(make_intent("LONG")))
    id_b = fake_b.create_calls[0]["client_order_index"]

    assert id_a2 > id_a1 >= 1_000_000  # monotonic within a session, seeded from clock
    assert id_b > id_a1  # a restart must never collide with the previous session's ids


def test_placed_order_id_comes_from_injected_resolver_not_the_send_response():
    async def filled(order_index):
        return "filled"

    async def resolve_fn(client_order_index):
        return 777  # nothing like the sequential fake default

    broker, fake, limiter, _ = make_broker(status_fn=filled, resolve_fn=resolve_fn)

    order_index = asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert order_index == 777  # the exchange id the resolver reports, not client id
    assert limiter.acquires == signer_call_count(fake) == 1


def test_drift_triggers_single_bounded_replace_then_fill():
    polls = {"n": 0}

    async def status_fn(order_index):
        polls["n"] += 1
        return "open" if polls["n"] == 1 else "filled"

    async def mid_fn():
        return 100_200.0  # > entry * (1 + 0.0005): beyond tolerance for a LONG

    broker, fake, limiter, _ = make_broker(status_fn=status_fn, mid_fn=mid_fn)
    spec = make_spec()

    order_index = asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert len(fake.create_calls) == 2
    assert fake.cancel_calls == [4242]  # exactly one clean cancel before the re-place
    replacement = fake.create_calls[1]
    cap = ENTRY * (1.0 + broker._chaser.max_slippage_pct)  # 100_050 slippage ceiling
    assert replacement["price"] == scale_price(cap, spec) == 1_000_500
    assert replacement["price"] > fake.create_calls[0]["price"]  # LONG replaced upward
    # Post-only discipline: the new buy limit never crosses the drifting mid.
    assert replacement["price"] / (10 ** spec.price_decimals) < 100_200.0
    assert replacement["client_order_index"] != fake.create_calls[0]["client_order_index"]
    assert order_index == 4243
    assert broker.stats["replaces"] == 1
    assert broker.stats["orders_placed"] == 2
    assert limiter.acquires == signer_call_count(fake) == 3


def test_replace_ceiling_cancels_live_order_and_raises_chaser_exhausted():
    async def always_open(order_index):
        return "open"

    async def mid_fn():
        return 100_200.0  # permanently beyond the LONG tolerance

    broker, fake, limiter, recorder = make_broker(
        status_fn=always_open,
        mid_fn=mid_fn,
        chaser_overrides={"max_replace_count": 2},
    )

    with pytest.raises(ChaserExhausted, match="replace"):
        asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert broker.stats["replaces"] == 2  # == max_replace_count, never loosened
    assert fake.cancel_calls == [4242, 4243]  # every live order cancelled cleanly
    assert len(fake.create_calls) == 2
    assert recorder.now_ms < 30 * 60 * 1000  # exhausted long before the wall clock
    assert limiter.acquires == signer_call_count(fake) == 4


def test_timeout_cancels_cleanly_and_raises_chaser_timeout():
    async def always_open(order_index):
        return "open"

    async def mid_fn():
        return ENTRY  # no drift: only the wall clock can end this chase

    async def resolve_fn(client_order_index):
        return 777  # id differs from client id: cancels must target the resolved id

    broker, fake, limiter, recorder = make_broker(
        status_fn=always_open,
        mid_fn=mid_fn,
        resolve_fn=resolve_fn,
        chaser_overrides={"timeout_minutes": 0.05},  # 3000 ms
    )

    with pytest.raises(ChaserTimeout, match="timeout"):
        asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert broker.stats["replaces"] == 0
    assert fake.cancel_calls == [777]  # clean cancel of the resolved exchange order id
    assert recorder.now_ms == 3000  # cancel lands exactly on the deadline, not one poll late
    assert limiter.acquires == signer_call_count(fake) == 2


def test_fill_at_the_deadline_poll_returns_the_fill_not_a_timeout():
    async def filled_at_deadline(order_index):
        return "filled"  # the final poll is exactly the deadline poll

    async def resolve_fn(client_order_index):
        return 777

    broker, fake, limiter, recorder = make_broker(
        status_fn=filled_at_deadline,
        mid_fn=None,
        resolve_fn=resolve_fn,
        chaser_overrides={"timeout_minutes": 0.05},  # 3000 ms
    )

    order_index = asyncio.run(broker.submit_entry_chase(make_intent("LONG")))

    assert order_index == 777  # a last-window fill must win over the timeout
    assert recorder.now_ms == 3000  # ...and be observed exactly on time
    assert fake.cancel_calls == []


def test_submit_protection_sends_exactly_two_reduce_only_orders_long():
    broker, fake, limiter, _ = make_broker()
    spec = make_spec()

    sl_index, tp_index = asyncio.run(broker.submit_protection(make_position("LONG")))

    assert len(fake.create_calls) == 2
    assert fake.cancel_calls == []
    sl_call, tp_call = fake.create_calls
    assert sl_call["order_type"] == 2  # ORDER_TYPE_STOP_LOSS
    assert sl_call["trigger_price"] == scale_price(STOP, spec)
    assert sl_call["reduce_only"] is True
    assert sl_call["is_ask"] is True  # LONG exits sell
    assert sl_call["time_in_force"] == 0  # IOC, mirroring SDK create_sl_order
    assert sl_call["price"] == scale_price(STOP, spec)
    assert tp_call["order_type"] == 0  # resting reduceOnly limit
    assert tp_call["price"] == scale_price(TAKE, spec)
    assert tp_call["trigger_price"] == 0  # NIL_TRIGGER_PRICE: no trigger, rests on book
    assert tp_call["reduce_only"] is True
    assert tp_call["is_ask"] is True
    assert tp_call["time_in_force"] == 1  # GOOD_TILL_TIME
    assert sl_call["base_amount"] == tp_call["base_amount"] == scale_size(0.002, spec)
    assert (sl_index, tp_index) == (4242, 4243)
    assert limiter.acquires == signer_call_count(fake) == 2


def test_submit_protection_sends_exactly_two_reduce_only_orders_short():
    broker, fake, limiter, _ = make_broker()
    spec = make_spec()

    sl_index, tp_index = asyncio.run(broker.submit_protection(make_position("SHORT")))

    sl_call, tp_call = fake.create_calls
    assert sl_call["is_ask"] is False  # SHORT exits buy
    assert tp_call["is_ask"] is False
    assert sl_call["trigger_price"] == scale_price(TAKE, spec)  # SHORT SL sits above entry
    assert tp_call["price"] == scale_price(STOP, spec)  # SHORT TP sits below entry
    assert sl_call["reduce_only"] is True and tp_call["reduce_only"] is True
    assert (sl_index, tp_index) == (4242, 4243)
    assert limiter.acquires == signer_call_count(fake) == 2


def test_submit_protection_rejects_exits_on_wrong_side_of_entry():
    broker, fake, _, _ = make_broker()

    wrong_tp = make_position("LONG", take_profit=STOP - 100.0)  # TP below entry for LONG
    with pytest.raises(ValueError, match="stop_loss < entry_price < take_profit"):
        asyncio.run(broker.submit_protection(wrong_tp))
    assert fake.create_calls == []

    wrong_sl = make_position("SHORT", stop_loss=ENTRY - 100.0)  # SL below entry for SHORT
    with pytest.raises(ValueError, match="take_profit < entry_price < stop_loss"):
        asyncio.run(broker.submit_protection(wrong_sl))
    assert fake.create_calls == []


def test_rate_limit_wait_precedes_signer_calls_and_every_call_acquires():
    limiter_clock = {"t": 0.0}
    sleeps: list[float] = []

    async def sleep_fn(seconds: float) -> None:
        sleeps.append(seconds)
        limiter_clock["t"] += seconds  # freeing the slot is what advances the window

    limiter = CountingLimiter(max_requests=2, now_fn=lambda: limiter_clock["t"], prefill=2)
    expected_wait = limiter.seconds_until_slot()
    assert expected_wait > 0
    broker, fake, _, _ = make_broker(limiter=limiter, sleep_fn=sleep_fn)

    asyncio.run(broker.submit_protection(make_position("LONG")))

    assert sleeps == [expected_wait]  # waited exactly seconds_until_slot before the call
    assert broker.stats["waits"] == 1
    assert len(fake.create_calls) == 2
    assert fake.cancel_calls == []
    # Every signer call went through a successful try_acquire (2 = SL + TP).
    assert limiter.acquires == signer_call_count(fake) == 2


def test_cancel_order_propagates_exchange_error_as_runtime_error():
    fake = FakeSigner(cancel_error="order not found: 999")
    broker, fake, limiter, _ = make_broker(signer=fake)

    with pytest.raises(RuntimeError, match="order not found: 999"):
        asyncio.run(broker.cancel_order(777))

    assert fake.cancel_calls == [777]
    assert broker.stats["cancels"] == 0  # failed cancels are not counted as done
    assert limiter.acquires == signer_call_count(fake) == 1


def test_default_status_mid_and_resolver_injectables_raise_not_implemented():
    recorder = Recorder()

    def raw_broker(**overrides):
        kwargs = dict(
            signer=FakeSigner(),
            market_spec=make_spec(),
            rate_limiter=CountingLimiter(),
            config=LiveConfig(),
            now_fn=recorder.now,
            sleep_fn=recorder.sleep,
        )
        kwargs.update(overrides)
        return TestnetBroker(**kwargs)

    with pytest.raises(NotImplementedError, match="resolve_order_index_fn"):
        asyncio.run(raw_broker().submit_entry_chase(make_intent("LONG")))

    async def open_forever(order_index):
        return "open"

    async def resolve_fn(client_order_index):
        return 4242

    with pytest.raises(NotImplementedError, match="order_status_fn"):
        asyncio.run(
            raw_broker(resolve_order_index_fn=resolve_fn).submit_entry_chase(
                make_intent("LONG")
            )
        )

    with pytest.raises(NotImplementedError, match="mid_price_fn"):
        asyncio.run(
            raw_broker(
                resolve_order_index_fn=resolve_fn, order_status_fn=open_forever
            ).submit_entry_chase(make_intent("LONG"))
        )


def test_constructor_rejects_signer_without_cancel_order():
    class HalfSigner:
        async def create_order(self, **kwargs):
            raise AssertionError("create_order must not be reached")

    with pytest.raises(ValueError, match="cancel_order"):
        TestnetBroker(
            signer=HalfSigner(),
            market_spec=make_spec(),
            rate_limiter=CountingLimiter(),
            config=LiveConfig(),
        )
