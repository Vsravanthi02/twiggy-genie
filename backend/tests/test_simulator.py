"""Order lifecycle simulator. Time is injected (process_tick(now=...)); nothing here sleeps or waits."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.main import create_app
from app.models import Order
from app.simulator import order_simulator
from app.simulator.order_simulator import NEXT_STATUS, process_tick, run_simulator
from tests.conftest import make_test_engine
from tests.test_orders import T0, cancel, get, make_order

STEPS = {"PLACED": 5, "ACCEPTED": 10, "PREPARING": 20, "OUT_FOR_DELIVERY": 20}


@pytest.fixture()
def factory(shop_engine):
    return sessionmaker(bind=shop_engine, expire_on_commit=False)


def status_of(engine, order_id):
    with Session(engine) as s:
        return s.get(Order, order_id).status


def tick(factory, at, **kw):
    return process_tick(factory, now=at, step_seconds=STEPS, **kw)


@pytest.mark.parametrize("status,nxt,delay", [(s, n, STEPS[s]) for s, n in NEXT_STATUS.items()])
def test_each_transition_happens_exactly_at_its_delay(shop_engine, factory, shop_user, status, nxt, delay):
    order_id = make_order(shop_engine, shop_user().id, status=status, created_at=T0)
    assert tick(factory, T0 + timedelta(seconds=delay - 0.001)) == 0
    assert status_of(shop_engine, order_id) == status                      # not early
    assert tick(factory, T0 + timedelta(seconds=delay)) == 1
    assert status_of(shop_engine, order_id) == nxt
    with Session(shop_engine) as s:                                        # the transition time is persisted
        stored = s.get(Order, order_id).updated_at
    assert stored.replace(tzinfo=None) == (T0 + timedelta(seconds=delay)).replace(tzinfo=None)


def test_a_full_lifecycle_through_ticks_ending_in_a_terminal_state(shop_engine, factory, shop_user, shop_client):
    user = shop_user()
    order_id = make_order(shop_engine, user.id, created_at=T0)
    now, seen = T0, ["PLACED"]
    for status in ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"):
        now += timedelta(seconds=STEPS[status])
        assert tick(factory, now) == 1
        seen.append(get(shop_client, user, order_id).json()["status"])      # visible through the tracking API
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert tick(factory, now + timedelta(days=1)) == 0 and status_of(shop_engine, order_id) == "DELIVERED"


def test_a_tick_advances_at_most_one_step_even_when_far_overdue(shop_engine, factory, shop_user):
    order_id = make_order(shop_engine, shop_user().id, created_at=T0)
    assert tick(factory, T0 + timedelta(days=3)) == 1
    assert status_of(shop_engine, order_id) == "ACCEPTED"


def test_a_restart_resumes_from_the_database(shop_engine, factory, shop_user, shop_template):
    order_id = make_order(shop_engine, shop_user().id, created_at=T0)
    tick(factory, T0 + timedelta(seconds=5))                                # worker 1: PLACED -> ACCEPTED
    factory.kw["bind"].dispose()                                            # "application restart": every connection is gone
    new_engine = make_test_engine(str(shop_engine.url))
    new_factory = sessionmaker(bind=new_engine, expire_on_commit=False)
    assert status_of(new_engine, order_id) == "ACCEPTED"                    # state survived
    assert tick(new_factory, T0 + timedelta(seconds=15)) == 1               # worker 2 continues: ACCEPTED -> PREPARING
    assert status_of(new_engine, order_id) == "PREPARING"
    new_engine.dispose()


def test_a_cancelled_order_never_advances(shop_engine, factory, shop_user, shop_client):
    user = shop_user()
    order_id = make_order(shop_engine, user.id, created_at=T0, updated_at=T0)
    assert cancel(shop_client, user, order_id).status_code == 200
    assert tick(factory, T0 + timedelta(days=1)) == 0
    assert status_of(shop_engine, order_id) == "CANCELLED"


def test_a_delivered_order_is_terminal(shop_engine, factory, shop_user):
    order_id = make_order(shop_engine, shop_user().id, status="DELIVERED", created_at=T0)
    assert tick(factory, T0 + timedelta(days=30)) == 0 and status_of(shop_engine, order_id) == "DELIVERED"


def test_transitions_never_go_backwards(shop_engine, factory, shop_user):
    order = list(NEXT_STATUS)
    ids = {s: make_order(shop_engine, shop_user().id, status=s, created_at=T0) for s in order}
    for step in range(6):
        tick(factory, T0 + timedelta(days=1, minutes=step))
        for s, order_id in ids.items():
            assert (order + ["DELIVERED"]).index(status_of(shop_engine, order_id)) >= order.index(s)


def test_several_orders_are_processed_independently(shop_engine, factory, shop_user):
    due = [make_order(shop_engine, shop_user().id, created_at=T0) for _ in range(3)]
    fresh = make_order(shop_engine, shop_user().id, created_at=T0 + timedelta(seconds=4))
    cancelled = make_order(shop_engine, shop_user().id, status="CANCELLED", created_at=T0)
    assert tick(factory, T0 + timedelta(seconds=5)) == 3
    assert [status_of(shop_engine, i) for i in due] == ["ACCEPTED"] * 3
    assert status_of(shop_engine, fresh) == "PLACED" and status_of(shop_engine, cancelled) == "CANCELLED"


def test_step_durations_come_from_configuration(shop_engine, factory, shop_user, monkeypatch):
    monkeypatch.setenv("SIMULATOR_PLACED_SECONDS", "1")
    order_id = make_order(shop_engine, shop_user().id, created_at=T0)
    assert process_tick(factory, now=T0 + timedelta(seconds=1)) == 1 and status_of(shop_engine, order_id) == "ACCEPTED"
    monkeypatch.setenv("SIMULATOR_ACCEPTED_SECONDS", "0")
    with pytest.raises(RuntimeError):
        process_tick(factory, now=T0)


def test_a_failing_order_does_not_stop_the_others(shop_engine, factory, shop_user, monkeypatch, caplog):
    ids = [make_order(shop_engine, shop_user().id, created_at=T0) for _ in range(2)]
    real = Session.execute
    state = {"failed": False}

    def flaky(self, statement, *a, **kw):
        if not state["failed"] and getattr(statement, "is_update", False):
            state["failed"] = True
            raise RuntimeError("simulated database failure")
        return real(self, statement, *a, **kw)

    monkeypatch.setattr(Session, "execute", flaky)
    assert tick(factory, T0 + timedelta(seconds=5)) == 1                   # one failed, one succeeded
    monkeypatch.undo()
    assert sorted(status_of(shop_engine, i) for i in ids) == ["ACCEPTED", "PLACED"]
    assert "simulator could not advance an order" in caplog.text and "RuntimeError" in caplog.text


# ---------------- the async worker and app integration ----------------
def test_worker_ticks_with_the_injected_clock_and_stops_promptly():
    calls = []

    async def scenario():
        stop = asyncio.Event()
        times = iter(T0 + timedelta(seconds=n) for n in range(100))

        def stub(factory, now):
            calls.append(now)
            if len(calls) == 3:
                stop.set()

        original = order_simulator.process_tick
        order_simulator.process_tick = stub
        try:
            await asyncio.wait_for(run_simulator(object(), stop, poll_interval=0.01, clock=lambda: next(times)), timeout=5)
        finally:
            order_simulator.process_tick = original

    asyncio.run(scenario())
    assert calls == [T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)]


def test_worker_survives_a_failing_tick():
    calls = []

    async def scenario():
        stop = asyncio.Event()

        def stub(factory, now):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            stop.set()

        original = order_simulator.process_tick
        order_simulator.process_tick = stub
        try:
            await asyncio.wait_for(run_simulator(object(), stop, poll_interval=0.01), timeout=5)
        finally:
            order_simulator.process_tick = original

    asyncio.run(scenario())
    assert len(calls) == 2


def _run_app_with_stub_worker(monkeypatch, enabled, factory):
    from fastapi.testclient import TestClient

    events = []

    async def stub_worker(session_factory, stop, **kw):
        events.append(("started", session_factory is factory))
        await stop.wait()
        events.append("stopped")

    import app.main as main_module

    monkeypatch.setattr(main_module, "run_simulator", stub_worker)
    monkeypatch.setenv("SIMULATOR_ENABLED", enabled)
    application = create_app()
    application.state.session_factory = factory
    with TestClient(application):
        assert events == ([("started", True)] if enabled == "true" else [])
    return events


def test_app_starts_and_cleanly_stops_the_simulator(monkeypatch, factory):
    assert _run_app_with_stub_worker(monkeypatch, "true", factory) == [("started", True), "stopped"]


def test_the_simulator_can_be_disabled(monkeypatch, factory):
    assert _run_app_with_stub_worker(monkeypatch, "false", factory) == []
