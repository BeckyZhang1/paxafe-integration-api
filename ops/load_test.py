"""Measure local intake and check every accepted event through its status URL."""

import argparse
import json
import secrets
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from time import monotonic, sleep, time_ns
from urllib.error import URLError

from smoke import BASE, SAMPLES, WEBHOOK, fresh, request


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return n


def submit(payload):
    start = monotonic()
    try:
        code, _, receipt = request(WEBHOOK, payload)
        if code == 202 and not receipt["duplicate"]:
            return receipt["event_id"], (monotonic() - start) * 1000
        return None, f"HTTP {code}"
    except (OSError, URLError, ValueError, KeyError, TypeError) as error:
        return None, type(error).__name__


def status(event_id):
    try:
        code, _, event = request("/api/events/" + event_id)
        if code == 200:
            return event["status"]
        return f"HTTP {code}"
    except (OSError, ValueError, KeyError, TypeError) as error:
        return type(error).__name__


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=positive, default=2000)
    parser.add_argument("--concurrency", type=positive, default=20)
    args = parser.parse_args()
    if BASE != "http://web:8000":
        parser.error("Only the local Compose web service is allowed")
    sample = json.loads(SAMPLES.read_text())["payloads"][0]["payload"]
    first = 10**14 + secrets.randbelow(9 * 10**14 - 100)
    epoch = time_ns() // 1_000_000 - args.events
    payloads = [fresh(sample, str(first + i % 100), epoch + i) for i in range(args.events)]
    states = {}
    failures = Counter()
    times = []
    with ThreadPoolExecutor(args.concurrency) as pool:
        start = monotonic()
        for event_id, elapsed in pool.map(submit, payloads):
            if event_id is None:
                failures[elapsed] += 1
            elif event_id in states:
                failures["repeated event ID"] += 1
            else:
                states[event_id] = "pending"
                times.append(elapsed)
        duration = monotonic() - start
        print(f"accepted={len(states)} failed={sum(failures.values())} {dict(failures)}")
        print(f"accepted/s={len(states) / duration:.2f} intake_s={duration:.2f}")
        if times:
            times.sort()
            for p in (50, 95, 99):
                print(f"POST p{p}={times[ceil(len(times) * p / 100) - 1]:.2f} ms")
        pending = list(states)
        deadline = monotonic() + 600
        while pending and monotonic() < deadline:
            states.update(zip(pending, pool.map(status, pending), strict=True))
            pending = [i for i in pending if states[i] not in ("completed", "dead_letter")]
            if pending:
                sleep(1)
        print(f"elapsed_s={monotonic() - start:.2f} remaining={len(pending)}")
        print("Final states", dict(Counter(states.values())))
        return int(bool(failures) or any(s != "completed" for s in states.values()))


if __name__ == "__main__":
    raise SystemExit(main())
