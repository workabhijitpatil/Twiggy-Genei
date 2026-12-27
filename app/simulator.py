"""Background order-status simulator: PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from typing import Any

from app.config import ORDER_SIM_INTERVAL_SECONDS
from app.db import get_db, row_to_order

logger = logging.getLogger("twiggy.simulator")

ORDER_LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE_STATES = {"PLACED", "ACCEPTED", "PREPARING"}


class OrderEventBroker:
    """In-memory pub/sub broker for SSE live order tracking updates (G3)."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def subscribe(self, order_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
        self._subscribers[order_id].add(q)
        return q

    def unsubscribe(self, order_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subscribers.get(order_id)
        if subs:
            subs.discard(q)
            if not subs:
                self._subscribers.pop(order_id, None)

    def publish(self, order: dict[str, Any]) -> None:
        subs = self._subscribers.get(order["id"])
        if not subs:
            return
        for q in list(subs):
            try:
                q.put_nowait(order)
            except asyncio.QueueFull:
                pass


broker = OrderEventBroker()


def advance_order_status(order_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    """Advance a single active order to its next lifecycle state."""
    now = int(time.time())
    with get_db() as conn:
        if user_id:
            row = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user_id)).fetchone()
        else:
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not row:
            return None
        current = row["status"]
        if current not in ORDER_LIFECYCLE or current == "DELIVERED":
            return row_to_order(row)
        idx = ORDER_LIFECYCLE.index(current)
        next_status = ORDER_LIFECYCLE[idx + 1]
        history = json.loads(row["status_history_json"] or "[]")
        history.append({"status": next_status, "timestamp": now})
        conn.execute(
            "UPDATE orders SET status = ?, status_history_json = ?, updated_at = ? WHERE id = ?",
            (next_status, json.dumps(history), now, order_id),
        )
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        order = row_to_order(updated)
    broker.publish(order)
    return order


def sync_order_status(order_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    """Lazily advance an order based on elapsed time since created_at (serverless-friendly).

    Works identically on Vercel (no background loop needed) and locally.
    """
    if ORDER_SIM_INTERVAL_SECONDS <= 0:
        return None
    now = int(time.time())
    with get_db() as conn:
        if user_id:
            row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = UPPER(?) AND user_id = ?", (order_id, user_id)).fetchone()
        else:
            row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = UPPER(?)", (order_id,)).fetchone()
        if not row:
            return None
        current = row["status"]
        if current not in ORDER_LIFECYCLE or current == "DELIVERED":
            return row_to_order(row)

        created_at = int(row["created_at"])
        cur_idx = ORDER_LIFECYCLE.index(current)
        target_idx = min(len(ORDER_LIFECYCLE) - 1, int(max(0, now - created_at) // ORDER_SIM_INTERVAL_SECONDS))
        if target_idx <= cur_idx:
            return row_to_order(row)

        history = json.loads(row["status_history_json"] or "[]")
        for step in range(cur_idx + 1, target_idx + 1):
            step_ts = min(now, int(created_at + step * ORDER_SIM_INTERVAL_SECONDS))
            history.append({"status": ORDER_LIFECYCLE[step], "timestamp": step_ts})
        next_status = ORDER_LIFECYCLE[target_idx]
        conn.execute(
            "UPDATE orders SET status = ?, status_history_json = ?, updated_at = ? WHERE id = ?",
            (next_status, json.dumps(history), now, row["id"]),
        )
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (row["id"],)).fetchone()
        order = row_to_order(updated)
    broker.publish(order)
    return order


def tick_active_orders(min_age_seconds: float | None = None) -> list[dict[str, Any]]:
    """Advance all non-terminal orders older than min_age_seconds."""
    interval = ORDER_SIM_INTERVAL_SECONDS if min_age_seconds is None else min_age_seconds
    now = time.time()
    advanced: list[dict[str, Any]] = []
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, updated_at FROM orders WHERE status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY')"
        ).fetchall()
    for r in rows:
        if (now - float(r["updated_at"])) >= interval:
            updated = advance_order_status(r["id"])
            if updated:
                advanced.append(updated)
    return advanced


async def run_simulator_loop(stop_event: asyncio.Event) -> None:
    logger.info("Order simulator started (interval=%.1fs)", ORDER_SIM_INTERVAL_SECONDS)
    while not stop_event.is_set():
        try:
            tick_active_orders()
        except Exception as exc:
            logger.exception("Simulator tick failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(2.0, ORDER_SIM_INTERVAL_SECONDS / 2))
        except asyncio.TimeoutError:
            pass
    logger.info("Order simulator stopped.")
