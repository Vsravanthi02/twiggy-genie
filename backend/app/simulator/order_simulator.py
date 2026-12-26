"""Database-backed order lifecycle simulator.

PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED. CANCELLED and DELIVERED are terminal.

Each order's `updated_at` is the persisted moment it entered its current status (only status changes touch the
row), so everything is decided from the database and an application restart simply resumes: orders that are
overdue move on at the next tick. At most ONE step per order per tick.

Safety against concurrent workers and cancellation: a transition is a single conditional UPDATE
    UPDATE orders SET status = :next, updated_at = :now WHERE id = :id AND status = :current AND updated_at <= :cutoff
and counts only if exactly one row changed. If a cancel (or another worker) got there first, the status no longer
matches and the UPDATE changes nothing. No session is held across a sleep, and the async loop runs the blocking
database work in a worker thread.

These step durations are accelerated demo timings, unrelated to the real delivery ETA stored on the order.

Idle efficiency (so a free Neon database can suspend): while at least one order is active the loop polls every
SIMULATOR_POLL_INTERVAL_SECONDS exactly as before. When none is active it stops querying and sleeps until (a) an order
is placed (checkout_service.place_order calls notify_order_placed() AFTER its commit; REST, MCP and Genie all go through
it), (b) shutdown, or (c) a conservative recovery check (SIMULATOR_IDLE_RECOVERY_SECONDS, default 30 minutes) that only
guards against a missed wake-up. Lost wake-ups are prevented by ordering: the wake flag is cleared BEFORE the database
is read, so an order committed after the read always leaves the flag set and the next wait returns at once, and an order
committed before the read is seen by the read. Single-worker assumption: the wake-up is in-process; another process
placing orders would only be noticed by the recovery check.
"""
import asyncio
import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_simulator_idle_recovery_seconds, get_simulator_poll_interval_seconds, get_simulator_step_seconds
from app.models import Order

logger = logging.getLogger("twiggy.simulator")

ACTIVE_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY")  # every non-terminal status

# ---- in-process wake-up (thread-safe: orders are placed from worker threads) -------------------------------------
_wake_listeners: list[Callable[[], None]] = []
_listeners_lock = threading.Lock()


def add_wake_listener(listener: Callable[[], None]) -> Callable[[], None]:
    """Register a callable invoked (from any thread) after an order is committed. Returns a function that removes it."""
    with _listeners_lock:
        _wake_listeners.append(listener)

    def remove() -> None:
        with _listeners_lock:
            if listener in _wake_listeners:
                _wake_listeners.remove(listener)

    return remove


def notify_order_placed() -> None:
    """Tell the simulator an order was just committed. Never raises: a failed wake-up must not affect the order."""
    with _listeners_lock:
        listeners = list(_wake_listeners)
    for listener in listeners:
        try:
            listener()
        except Exception:  # e.g. the event loop is already closed during shutdown
            logger.debug("simulator wake-up listener failed", exc_info=True)


NEXT_STATUS = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}
BATCH_SIZE = 200


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def process_tick(session_factory: sessionmaker, now: datetime | None = None, step_seconds: dict[str, float] | None = None) -> int:
    """Advance every overdue order by one step. Returns how many transitions THIS call performed.

    `now` makes the clock injectable: tests pass a fixed time instead of waiting.
    """
    now = now or utc_now()
    steps = step_seconds or get_simulator_step_seconds()
    moved = 0
    for current, nxt in NEXT_STATUS.items():
        cutoff = now - timedelta(seconds=steps[current])
        with session_factory() as db:
            ids = list(db.scalars(
                select(Order.id).where(Order.status == current, Order.updated_at <= cutoff).order_by(Order.id).limit(BATCH_SIZE)
            ))
        for order_id in ids:
            with session_factory() as db:
                try:
                    result = db.execute(
                        update(Order)
                        .where(Order.id == order_id, Order.status == current, Order.updated_at <= cutoff)
                        .values(status=nxt, updated_at=now)
                    )
                    db.commit()
                    moved += result.rowcount == 1
                except Exception:
                    db.rollback()
                    logger.exception("simulator could not advance an order")  # no order or user data in the log line
    return moved


def has_active_orders(session_factory: sessionmaker) -> bool:
    """One cheap EXISTS query: is any order still moving through the lifecycle?"""
    with session_factory() as db:
        return bool(db.scalar(select(exists().where(Order.status.in_(ACTIVE_STATUSES)))))


def _tick_and_probe(session_factory: sessionmaker, now: datetime) -> bool:
    process_tick(session_factory, now)  # looked up at call time so tests can substitute it
    return has_active_orders(session_factory)


async def _wait_for_any(events: tuple[asyncio.Event, ...], timeout: float) -> None:
    """Return when any event is set or the timeout passes."""
    tasks = [asyncio.ensure_future(e.wait()) for e in events]
    try:
        await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run_simulator(
    session_factory: sessionmaker,
    stop: asyncio.Event,
    *,
    poll_interval: float | None = None,
    clock: Callable[[], datetime] = utc_now,
    idle_recovery: float | None = None,
    wake: asyncio.Event | None = None,
) -> None:
    """Background loop. Active orders: tick every poll interval. No active orders: no database access until woken."""
    interval = poll_interval or get_simulator_poll_interval_seconds()
    recovery = idle_recovery or get_simulator_idle_recovery_seconds()
    loop = asyncio.get_running_loop()
    wake = wake or asyncio.Event()
    remove = add_wake_listener(lambda: loop.call_soon_threadsafe(wake.set))
    try:
        while not stop.is_set():
            wake.clear()  # BEFORE reading the database: see the module docstring (lost wake-up prevention)
            active = True  # if the check itself fails, keep polling (the safe direction)
            try:
                active = await asyncio.to_thread(_tick_and_probe, session_factory, clock())
            except Exception:
                logger.exception("simulator tick failed")
            if stop.is_set():
                break
            await _wait_for_any((stop, wake), timeout=interval if active else recovery)
    finally:
        remove()
