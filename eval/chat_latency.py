"""Читает журнал агента из stdin, время в миллисекундах."""
import math
import re
import statistics
import sys


def first_status_times(lines):
    times = []
    for line in lines:
        match = re.search(r"\bchat\s+((?:\w+=\S+\s*)+)", line)
        if match:
            fields = dict(item.split("=", 1) for item in match[1].split())
            value = fields.get("first_status_ms", fields.get("first_event_ms"))
            if value is None or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
                raise ValueError("В записи chat отсутствует время первого статуса")
            times.append(float(value))
    return sorted(times)


if __name__ == "__main__":
    times = first_status_times(sys.stdin)
    if not times:
        sys.exit("В журнале нет записей chat")
    p95 = times[math.ceil(0.95 * len(times)) - 1]
    print(f"requests={len(times)} median_ms={statistics.median(times):g} p95_ms={p95}")
