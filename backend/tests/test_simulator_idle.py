"""The order simulator does not touch the database while idle, and wakes at once when an order is placed.

Deterministic: time is injected, database activity is counted through a wrapped session factory, and "idle" is proven by a
recovery interval far longer than any test (so any query during the wait would have to come from a wake-up, not a timer).
"""
import asyncio
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models import Order
from app.simulator import order_simulator
from app.simulator.order_simulator import add_wake_listener, notify_order_placed, run_simulator
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok
from tests.test_checkout import add, place, preview
from tests.test_genie_confirmation import approve, chat, dish, stage, user  # noqa: F401  (fixtures)
from tests.test_orders import make_order
from tests.shop_helpers import find_dish

LONG = 3600  # "never" for the purposes of a test


class Counting:
    """Wraps a session factory and counts how many sessions (database visits) were opened."""

    def __init__(self, factory):
        self.factory, self.count = factory, 0

    def __call__(self):
        self.count += 1
        return self.factory()


class Clock:
    """Every reading is one hour later, so every order is always overdue for its next step."""

    def __init__(self):
        self.t = datetime.now(timezone.utc)

    def __call__(self):
        self.t += timedelta(hours=1)
        return self.t


@pytest.fixture()
def factory(shop_engine):
    return sessionmaker(bind=shop_engine, expire_on_commit=False)


def status_of(engine, order_id):
    with Session(engine) as s:
        return s.scalar(select(Order.status).where(Order.id == order_id))


async def until(predicate, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < end, "condition not reached in time"
        await asyncio.sleep(0.005)


async def started(factory_, **kw):
    stop = asyncio.Event()
    task = asyncio.create_task(run_simulator(factory_, stop, **kw))
    return stop, task


async def finish(stop, task):
    stop.set()
    await asyncio.wait_for(task, timeout=5)


# ---------------------------------------------------------------------------------------------------- idle behaviour
def test_no_database_polling_while_idle(factory):
    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=LONG)
        await until(lambda: counting.count > 0)  # the startup check
        await asyncio.sleep(0.1)
        seen = counting.count
        await asyncio.sleep(0.5)  # 50 poll intervals would have passed
        assert counting.count == seen, "the idle simulator kept querying the database"
        await finish(stop, task)

    asyncio.run(scenario())


def test_startup_recovers_persisted_active_orders_and_keeps_polling_until_delivered(shop_engine, factory, shop_user):
    oid = make_order(shop_engine, shop_user().id, status="PLACED")

    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=LONG, clock=Clock())
        await until(lambda: status_of(shop_engine, oid) == "DELIVERED")  # four steps, no notification ever sent
        await until(lambda: counting.count > 0)
        await finish(stop, task)

    asyncio.run(scenario())


def test_active_orders_keep_the_normal_polling_cadence(shop_engine, factory, shop_user):
    oid = make_order(shop_engine, shop_user().id, status="PREPARING", updated_at=datetime.now(timezone.utc) + timedelta(days=1))  # never overdue

    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=LONG)
        await asyncio.sleep(0.05)
        first = counting.count
        await asyncio.sleep(0.3)
        assert counting.count > first + 5, "an active order must keep the simulator polling"
        assert status_of(shop_engine, oid) == "PREPARING"
        await finish(stop, task)

    asyncio.run(scenario())


def test_returns_to_idle_after_the_last_order_reaches_a_terminal_state(shop_engine, factory, shop_user):
    make_order(shop_engine, shop_user().id, status="OUT_FOR_DELIVERY")

    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=LONG, clock=Clock())
        await until(lambda: counting.count > 0)
        await asyncio.sleep(0.2)
        seen = counting.count
        await asyncio.sleep(0.4)
        assert counting.count == seen, "still polling after every order is terminal"
        await finish(stop, task)

    asyncio.run(scenario())


def test_an_order_placed_while_idle_wakes_the_simulator_immediately(shop_engine, factory, shop_user):
    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=LONG, clock=Clock())
        await until(lambda: counting.count > 0)
        await asyncio.sleep(0.1)
        oid = make_order(shop_engine, shop_user().id, status="PLACED")  # committed ...
        await asyncio.to_thread(notify_order_placed)                    # ... then announced, from another thread, as place_order does
        await until(lambda: status_of(shop_engine, oid) == "DELIVERED")
        await finish(stop, task)

    asyncio.run(scenario())


def test_a_cancelled_order_is_never_advanced_and_the_simulator_goes_idle(shop_engine, factory, shop_user):
    oid = make_order(shop_engine, shop_user().id, status="PLACED")
    with Session(shop_engine) as s, s.begin():
        s.execute(update(Order).where(Order.id == oid).values(status="CANCELLED"))  # cancelled before the simulator ever sees it

    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=LONG, clock=Clock())
        await until(lambda: counting.count > 0)
        await asyncio.sleep(0.2)
        seen = counting.count
        await asyncio.sleep(0.3)
        assert status_of(shop_engine, oid) == "CANCELLED" and counting.count == seen
        await finish(stop, task)

    asyncio.run(scenario())


def test_a_wake_up_that_arrives_during_a_tick_is_not_lost(monkeypatch):
    """The race: an order is committed and announced AFTER the simulator read the database but BEFORE it starts waiting."""
    ticks = []

    def fake_tick(factory_, now):
        ticks.append(now)
        if len(ticks) == 1:
            notify_order_placed()  # lands mid-tick, i.e. after wake was cleared and (in real life) after the read

    monkeypatch.setattr(order_simulator, "process_tick", fake_tick)
    monkeypatch.setattr(order_simulator, "has_active_orders", lambda f: False)  # the read saw nothing: the simulator will go idle

    async def scenario():
        stop, task = await started(object(), poll_interval=0.01, idle_recovery=LONG)
        await until(lambda: len(ticks) >= 2, timeout=3)  # the second tick came from the saved wake-up, not from the hour-long timer
        await finish(stop, task)

    asyncio.run(scenario())


def test_the_recovery_check_still_runs_if_a_wake_up_is_ever_missed(shop_engine, factory, shop_user):
    async def scenario():
        counting = Counting(factory)
        stop, task = await started(counting, poll_interval=0.01, idle_recovery=0.2, clock=Clock())
        await until(lambda: counting.count > 0)
        oid = make_order(shop_engine, shop_user().id, status="PLACED")  # placed with NO notification
        await until(lambda: status_of(shop_engine, oid) == "DELIVERED", timeout=10)
        await finish(stop, task)

    asyncio.run(scenario())


def test_shutdown_while_idle_is_prompt_and_unregisters_the_wake_listener(factory):
    before = len(order_simulator._wake_listeners)

    async def scenario():
        stop, task = await started(Counting(factory), poll_interval=0.01, idle_recovery=LONG)
        await asyncio.sleep(0.1)
        assert len(order_simulator._wake_listeners) == before + 1
        await finish(stop, task)  # must not wait for the hour-long recovery sleep

    asyncio.run(scenario())
    assert len(order_simulator._wake_listeners) == before


def test_a_failing_wake_listener_never_raises():
    def boom():
        raise RuntimeError("loop closed")

    remove = add_wake_listener(boom)
    try:
        notify_order_placed()
    finally:
        remove()


# ------------------------------------------------------------------------------- every placement path announces itself
@pytest.fixture()
def wakes():
    seen = []
    remove = add_wake_listener(lambda: seen.append(1))
    yield seen
    remove()


def _stage_rest(shop_client, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"], budget=500, regular=True)
    add(shop_client, user, find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")["id"])
    return user, preview(shop_client, user).json()["confirmation_id"]


def test_rest_placement_wakes_the_simulator_once_after_commit(shop_client, shop_user, wakes):
    user, cid = _stage_rest(shop_client, shop_user)
    assert wakes == []  # a preview creates no order and wakes nothing
    assert place(shop_client, user, cid).status_code == 200
    assert wakes == [1]
    assert place(shop_client, user, cid).status_code != 200 and wakes == [1]  # replaying the same confirmation places nothing and wakes nothing


def test_failed_or_rolled_back_placement_does_not_wake(shop_client, shop_user, wakes, shop_engine):
    user, cid = _stage_rest(shop_client, shop_user)
    assert place(shop_client, user, str(uuid.uuid4())).status_code != 200  # unknown confirmation
    other = shop_user(city="Bengaluru", diet="veg", regular=True)
    assert place(shop_client, other, cid).status_code != 200                # someone else's confirmation
    add(shop_client, user, find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut", nth=1)["id"])  # cart changes: the preview is stale
    assert place(shop_client, user, cid).status_code != 200
    assert wakes == []


def test_mcp_placement_wakes_the_simulator(mcp_server, shop_user, wakes):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"], budget=500)
    from tests.mcp_support import token_of

    dish = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    cid = ok(mcp_call(mcp_server, token_of(user), "preview_order"))["confirmation_id"]
    assert wakes == []
    ok(mcp_call(mcp_server, token_of(user), "place_order", confirmation_id=cid))
    assert wakes == [1]


def test_genie_placement_wakes_the_simulator(mcp_server, chat, genie, user, dish, wakes):  # noqa: F811
    r1 = stage(mcp_server, genie, chat, user, dish)
    assert wakes == []  # the preview and the question wake nothing
    r2 = approve(chat, r1)
    assert r2.types.count("order_placed") == 1 and wakes == [1]
