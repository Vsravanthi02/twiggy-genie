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
"""
import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_simulator_poll_interval_seconds, get_simulator_step_seconds
from app.models import Order

logger = logging.getLogger("twiggy.simulator")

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


async def run_simulator(
    session_factory: sessionmaker,
    stop: asyncio.Event,
    *,
    poll_interval: float | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> None:
    """Background loop: tick, then wait for the poll interval or for shutdown, whichever comes first."""
    interval = poll_interval or get_simulator_poll_interval_seconds()
    while not stop.is_set():
        try:
            await asyncio.to_thread(process_tick, session_factory, clock())
        except Exception:
            logger.exception("simulator tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass