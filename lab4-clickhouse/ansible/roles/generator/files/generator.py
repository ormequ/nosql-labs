#!/usr/bin/env python3
"""Event generator for mock microservices: stream (systemd) or backfill N days of history"""
import math
import os
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

import clickhouse_driver

DB = "service_metrics"
EVENTS = "http_events"
RUNTIME = "runtime_metrics"

# endpoint and its median latency in ms
SERVICES = {
    "billing-api": [("PUT /api/v1/invoice", 60), ("GET /api/v1/invoice", 30), ("POST /api/v1/payment", 180)],
    "auth-service": [("POST /api/v1/login", 90), ("POST /api/v1/token/refresh", 20), ("GET /api/v1/user", 15)],
    "orders-api": [("POST /api/v1/order", 120), ("GET /api/v1/order", 35), ("GET /api/v1/catalog", 70)],
    "search-api": [("GET /api/v1/search", 900), ("GET /api/v1/suggest", 50)],
    "notify-worker": [("POST /internal/v1/send", 40), ("GET /health", 3)],
}
BASE_RPS = 240
NIGHT_FLOOR = 0.3  # night traffic as a fraction of base RPS


def rps_for(ts: datetime) -> float:
    """Daily seasonality: peak at 14:00 UTC, flat floor at night"""
    hour = ts.hour + ts.minute / 60
    return BASE_RPS * max(0.65 - 0.5 * ((hour - 14) / 12) ** 2, NIGHT_FLOOR)


COLUMNS = ("ts", "service", "endpoint", "status", "duration_ms", "trace_id", "instance")
RUNTIME_COLUMNS = ("ts", "service", "instance", "rss_mb", "gc_pause_ms")
INSTANCES = [f"{s}-{n}" for s in SERVICES for n in "123"]
LEAKY = "orders-api-2"  # the one instance that leaks memory
RESTART_HOUR = 3  # LEAKY is restarted every day at 03:00 UTC, which frees the leak
walk = {i: 0.0 for i in INSTANCES}


def make_event(ts: datetime) -> tuple:
    service = random.choices(list(SERVICES), weights=[3, 4, 3, 2, 1])[0]
    endpoint, median_ms = random.choice(SERVICES[service])
    duration_ms = max(1, int(random.lognormvariate(math.log(median_ms), 0.5)))
    # 1 % of 5xx stays under the 3 % warning line of the dashboard
    status = random.choices([200, 201, 400, 404, 500, 503], weights=[85, 9, 3, 2, 0.5, 0.5])[0]
    instance = service + "-" + random.choice("123")
    return (ts, service, endpoint, status, duration_ms, uuid.uuid4(), instance)


def connect():
    return clickhouse_driver.Client(
        host="127.0.0.1",
        user=os.environ["CH_USER"],
        password=os.environ["CH_PASSWORD"],
        database=DB,
    )


def runtime_rows(ts: datetime) -> list:
    """One sample per instance: RSS as a bounded random walk, plus a sawtooth leak on LEAKY"""
    rows = []
    for inst in INSTANCES:
        walk[inst] = min(40.0, max(-40.0, walk[inst] + random.uniform(-3, 3)))
        rss = 200 + walk[inst]
        if inst == LEAKY:
            restart = ts.replace(hour=RESTART_HOUR, minute=0, second=0, microsecond=0)
            rss += (ts - restart).total_seconds() % 86400 * 300 / 86400  # about 300 MiB a day
        # a bigger heap means longer collections
        gc = random.uniform(1, 4) + max(0.0, rss - 240) * 0.05
        rows.append((ts, inst.rsplit("-", 1)[0], inst, int(rss), round(gc, 2)))
    return rows


def insert(client, table, columns, rows):
    client.execute("INSERT INTO %s.%s (%s) VALUES" % (DB, table, ", ".join(columns)), rows)


def gen_window(cur, span):
    # one rate path for history and live: int(rps_for * span) events spread over the window
    return [
        make_event(cur + timedelta(seconds=random.uniform(0, span)))
        for _ in range(int(rps_for(cur) * span))
    ]


def stream():
    client = connect()
    start = datetime.now(timezone.utc)
    while True:
        # insert each 10 s window once it has ended, so no row is stamped in the future
        end = start + timedelta(seconds=10)
        time.sleep(max(0.0, (end - datetime.now(timezone.utc)).total_seconds()))
        insert(client, EVENTS, COLUMNS, gen_window(start, 10))
        insert(client, RUNTIME, RUNTIME_COLUMNS, runtime_rows(end))
        start = end


def backfill(days: int):
    client = connect()
    cur = datetime.now(timezone.utc) - timedelta(days=days)
    while True:
        # re-read now every chunk: the backfill catches up and ends seconds before the stream starts
        span = min(600.0, (datetime.now(timezone.utc) - cur).total_seconds())
        # stop on a sub-second remainder: the span shrinks forever otherwise
        if span < 1.0:
            break
        insert(client, EVENTS, COLUMNS, gen_window(cur, span))
        ticks = [cur + timedelta(seconds=10 * k) for k in range(int(span // 10))]
        insert(client, RUNTIME, RUNTIME_COLUMNS, [r for t in ticks for r in runtime_rows(t)])
        cur += timedelta(seconds=span)


def main():
    if sys.argv[1:2] == ["stream"]:
        stream()
    elif sys.argv[1:2] == ["backfill"] and len(sys.argv) == 3:
        backfill(int(sys.argv[2]))
    else:
        sys.exit("usage: generator.py stream | backfill <days>")


if __name__ == "__main__":
    main()
