"""Async 200-order / 100-moving-rider live load simulator for Tomato Live.

Usage:
    python scripts/simulate.py --base-url http://localhost:8000 --orders 200 --riders 100
"""

import argparse
import asyncio
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
import random
import statistics
import sys
import time
from typing import Any
from uuid import uuid4

import httpx


def _sign_webhook(raw_body: bytes, secret: str) -> str:
    timestamp = int(time.time())
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _isolated_anchor(lat: float | None, lng: float | None) -> dict[str, float]:
    if lat is not None and lng is not None:
        return {"lat": lat, "lng": lng}
    token = uuid4().int
    return {
        "lat": float((token % 80) - 40),
        "lng": float(((token // 80) % 280) - 140),
    }


def _percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


@dataclass
class SimulationState:
    """Shared mutable state tracking order lifecycle timings across async actors."""

    total_orders: int
    ready_at: dict[str, float] = field(default_factory=dict)
    assigned_at: dict[str, float] = field(default_factory=dict)
    dispatch_latencies_ms: list[float] = field(default_factory=list)
    delivered_ids: set[str] = field(default_factory=set)
    failed_orders: int = 0
    order_targets: dict[str, tuple[float, float, float, float]] = field(default_factory=dict)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def mark_ready(
        self,
        order_id: str,
        pickup_lat: float,
        pickup_lng: float,
        dropoff_lat: float,
        dropoff_lng: float,
    ) -> None:
        async with self.lock:
            self.ready_at[order_id] = time.perf_counter()
            self.order_targets[order_id] = (pickup_lat, pickup_lng, dropoff_lat, dropoff_lng)

    async def mark_assigned(self, order_id: str) -> None:
        now = time.perf_counter()
        async with self.lock:
            if order_id not in self.assigned_at:
                self.assigned_at[order_id] = now
                if order_id in self.ready_at:
                    self.dispatch_latencies_ms.append((now - self.ready_at[order_id]) * 1000.0)

    async def mark_delivered(self, order_id: str) -> None:
        async with self.lock:
            self.delivered_ids.add(order_id)
            if len(self.delivered_ids) + self.failed_orders >= self.total_orders:
                self.stop_event.set()

    async def mark_failed(self) -> None:
        async with self.lock:
            self.failed_orders += 1
            if len(self.delivered_ids) + self.failed_orders >= self.total_orders:
                self.stop_event.set()


def _move_toward(
    lat: float,
    lng: float,
    target_lat: float,
    target_lng: float,
    step_deg: float = 0.0025,
) -> tuple[float, float]:
    d_lat = target_lat - lat
    d_lng = target_lng - lng
    dist = (d_lat**2 + d_lng**2) ** 0.5
    if dist <= step_deg or dist == 0:
        return target_lat, target_lng
    ratio = step_deg / dist
    return lat + d_lat * ratio, lng + d_lng * ratio


async def _drive_order_to_ready(
    client: httpx.AsyncClient,
    state: SimulationState,
    customer: dict[str, Any],
    restaurant: dict[str, Any],
    anchor: dict[str, float],
    webhook_secret: str,
    semaphore: asyncio.Semaphore,
    idx: int,
) -> None:
    dropoff_lat = anchor["lat"] + random.uniform(-0.015, 0.015)
    dropoff_lng = anchor["lng"] + random.uniform(-0.015, 0.015)
    async with semaphore:
        try:
            create_resp = await client.post(
                "/api/orders",
                headers={
                    "Authorization": f"Bearer {customer['token']}",
                    "Idempotency-Key": f"sim-{uuid4().hex}",
                },
                json={
                    "restaurant_id": restaurant["id"],
                    "items": [{"name": f"Combo {idx % 5 + 1}", "price": 199.0, "quantity": 1}],
                    "dropoff_lat": dropoff_lat,
                    "dropoff_lng": dropoff_lng,
                },
            )
            create_resp.raise_for_status()
            order = create_resp.json()
            order_id = order["id"]

            pay_body = json.dumps(
                {
                    "id": f"sim_evt_{uuid4().hex}",
                    "type": "payment.succeeded",
                    "data": {"object": {"order_id": order_id}},
                }
            ).encode("utf-8")
            sig = _sign_webhook(pay_body, webhook_secret)
            pay_resp = await client.post(
                "/api/payments/webhook",
                content=pay_body,
                headers={"Content-Type": "application/json", "X-Signature": sig},
            )
            pay_resp.raise_for_status()

            ready_resp = await client.post(
                f"/api/orders/{order_id}/status",
                headers={"Authorization": f"Bearer {restaurant['token']}"},
                json={"status": "READY"},
            )
            ready_resp.raise_for_status()
            await state.mark_ready(
                order_id=order_id,
                pickup_lat=order["pickup_lat"],
                pickup_lng=order["pickup_lng"],
                dropoff_lat=order["dropoff_lat"],
                dropoff_lng=order["dropoff_lng"],
            )
        except Exception as exc:
            print(f"[order-{idx}] failed: {exc}", file=sys.stderr)
            await state.mark_failed()


async def _rider_loop(
    client: httpx.AsyncClient,
    state: SimulationState,
    rider: dict[str, Any],
    anchor: dict[str, float],
) -> None:
    rider_id = rider["id"]
    headers = {"Authorization": f"Bearer {rider['token']}"}
    lat = anchor["lat"] + random.uniform(-0.004, 0.004)
    lng = anchor["lng"] + random.uniform(-0.004, 0.004)
    active_orders: dict[str, str] = {}  # order_id -> stage ("TO_PICKUP" | "TO_DROPOFF")

    while not state.stop_event.is_set():
        # 1. Move rider and emit telemetry ping.
        target_lat = anchor["lat"] + random.uniform(-0.003, 0.003)
        target_lng = anchor["lng"] + random.uniform(-0.003, 0.003)
        if active_orders:
            first_oid, stage = next(iter(active_orders.items()))
            coords = state.order_targets.get(first_oid)
            if coords is not None:
                if stage == "TO_PICKUP":
                    target_lat, target_lng = coords[0], coords[1]
                else:
                    target_lat, target_lng = coords[2], coords[3]
        lat, lng = _move_toward(lat, lng, target_lat, target_lng)
        try:
            await client.post(
                f"/api/riders/{rider_id}/location",
                headers=headers,
                json={
                    "lat": lat,
                    "lng": lng,
                    "speed_kmh": round(random.uniform(20.0, 32.0), 1),
                    "heading": round(random.uniform(0.0, 359.0), 1),
                },
            )
        except Exception as exc:
            print(f"[rider-{rider_id[:8]}] location ping error: {exc}", file=sys.stderr)

        # 2. Poll and accept any pending offers assigned to this rider.
        try:
            offers_resp = await client.get(f"/api/riders/{rider_id}/offers", headers=headers)
            if offers_resp.status_code == 200:
                for offer in offers_resp.json().get("offers", []):
                    offer_id = offer["offer_id"]
                    order_id = offer["order_id"]
                    accept_resp = await client.post(
                        f"/api/riders/{rider_id}/offers/{offer_id}/accept",
                        headers=headers,
                    )
                    if accept_resp.status_code == 200:
                        await state.mark_assigned(order_id)
                        active_orders[order_id] = "TO_PICKUP"
        except Exception as exc:
            print(f"[rider-{rider_id[:8]}] offers error: {exc}", file=sys.stderr)

        # 3. Advance active orders through PICKED_UP -> DELIVERED.
        for order_id in list(active_orders.keys()):
            stage = active_orders[order_id]
            try:
                if stage == "TO_PICKUP":
                    resp = await client.post(
                        f"/api/orders/{order_id}/status",
                        headers=headers,
                        json={"status": "PICKED_UP"},
                    )
                    if resp.status_code == 200:
                        active_orders[order_id] = "TO_DROPOFF"
                elif stage == "TO_DROPOFF":
                    resp = await client.post(
                        f"/api/orders/{order_id}/status",
                        headers=headers,
                        json={"status": "DELIVERED"},
                    )
                    if resp.status_code == 200:
                        active_orders.pop(order_id, None)
                        await state.mark_delivered(order_id)
            except Exception as exc:
                print(f"[rider-{rider_id[:8]}] order {order_id[:8]} error: {exc}", file=sys.stderr)

        await asyncio.sleep(random.uniform(0.15, 0.35))


async def run_simulation(args: argparse.Namespace) -> int:
    anchor = _isolated_anchor(args.anchor_lat, args.anchor_lng)
    limits = httpx.Limits(max_connections=150, max_keepalive_connections=80)
    timeout = httpx.Timeout(20.0, connect=5.0)
    start_time = time.perf_counter()

    async with httpx.AsyncClient(
        base_url=args.base_url.rstrip("/"),
        limits=limits,
        timeout=timeout,
    ) as client:
        health = await client.get("/health")
        health.raise_for_status()
        print(
            f"Connected to {args.base_url} | anchor=({anchor['lat']}, {anchor['lng']}) "
            f"| orders={args.orders} | riders={args.riders}"
        )

        actors_resp = await client.post(
            "/api/eval/actors",
            json={
                "riders": args.riders,
                "restaurants": args.restaurants,
                "customers": args.customers,
                "near": anchor,
                "rider_capacity": args.rider_capacity,
            },
        )
        actors_resp.raise_for_status()
        actors = actors_resp.json()
        riders = actors["riders"]
        restaurants = actors["restaurants"]
        customers = actors["customers"]

        state = SimulationState(total_orders=args.orders)
        rider_tasks = [
            asyncio.create_task(_rider_loop(client, state, r, anchor))
            for r in riders
        ]

        semaphore = asyncio.Semaphore(args.concurrency)
        order_tasks = [
            asyncio.create_task(
                _drive_order_to_ready(
                    client=client,
                    state=state,
                    customer=customers[idx % len(customers)],
                    restaurant=restaurants[idx % len(restaurants)],
                    anchor=anchor,
                    webhook_secret=args.webhook_secret,
                    semaphore=semaphore,
                    idx=idx,
                )
            )
            for idx in range(args.orders)
        ]

        await asyncio.gather(*order_tasks)
        try:
            await asyncio.wait_for(state.stop_event.wait(), timeout=args.timeout_seconds)
        except TimeoutError:
            print(
                f"WARNING: Timed out after {args.timeout_seconds}s with "
                f"{len(state.delivered_ids)}/{args.orders} delivered.",
                file=sys.stderr,
            )
            state.stop_event.set()

        await asyncio.gather(*rider_tasks, return_exceptions=True)

        inv_resp = await client.get("/api/admin/invariants")
        inv_resp.raise_for_status()
        invariants = inv_resp.json()

    elapsed = time.perf_counter() - start_time
    latencies = state.dispatch_latencies_ms
    p50 = _percentile(latencies, 50)
    p95 = _percentile(latencies, 95)
    p_max = max(latencies) if latencies else 0.0
    avg = statistics.mean(latencies) if latencies else 0.0
    throughput = len(state.delivered_ids) / elapsed if elapsed > 0 else 0.0

    print("\n=== Tomato Live Simulation Summary ===")
    print(f"Delivered:          {len(state.delivered_ids)} / {args.orders}")
    print(f"Failed:             {state.failed_orders}")
    print(f"Elapsed:            {elapsed:.2f}s ({throughput:.2f} delivered/s)")
    print(
        f"Dispatch Latency:   p50={p50:.1f}ms | p95={p95:.1f}ms "
        f"| avg={avg:.1f}ms | max={p_max:.1f}ms"
    )
    print(f"Invariants Healthy: {invariants['healthy']}")
    print(json.dumps(invariants, indent=2))

    ok = (
        invariants.get("healthy") is True
        and len(state.delivered_ids) == args.orders
        and state.failed_orders == 0
    )
    return 0 if ok else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Tomato Live async load simulator")
    parser.add_argument("--base-url", default="http://localhost:8000", help="API base URL")
    parser.add_argument("--orders", type=int, default=200, help="Total orders to simulate")
    parser.add_argument("--riders", type=int, default=100, help="Number of moving riders")
    parser.add_argument("--restaurants", type=int, default=8, help="Number of restaurants")
    parser.add_argument("--customers", type=int, default=40, help="Number of customers")
    parser.add_argument("--rider-capacity", type=int, default=3, help="Concurrent order capacity per rider")
    parser.add_argument("--concurrency", type=int, default=25, help="Max concurrent order submissions")
    parser.add_argument(
        "--webhook-secret",
        default=os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test"),
        help="HMAC webhook signing secret",
    )
    parser.add_argument("--timeout-seconds", type=int, default=180, help="Max wait for deliveries")
    parser.add_argument("--anchor-lat", type=float, default=None, help="Optional fixed anchor latitude")
    parser.add_argument("--anchor-lng", type=float, default=None, help="Optional fixed anchor longitude")
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_simulation(parse_args())))
