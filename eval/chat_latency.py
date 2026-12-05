"""Читает журнал агента из stdin, время в миллисекундах."""
import math
import re
import statistics
import sys


def chat_times(lines):
    statuses, answers = [], []
    for line in lines:
        match = re.search(r"\bchat\s+((?:\w+=\S+\s*)+)", line)
        if match:
            fields = dict(item.split("=", 1) for item in match[1].split())
            value = fields.get("first_status_ms", fields.get("first_event_ms"))
            if value is None or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
                raise ValueError("В записи chat отсутствует время первого статуса")
            statuses.append(float(value))
            answer = fields.get("answer_ms", "None")
            if answer != "None":
                if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", answer):
                    raise ValueError("Некорректное время ответа в записи chat")
                answers.append(float(answer))
    return sorted(statuses), sorted(answers)


def first_status_times(lines):
    return chat_times(lines)[0]


def summary(name, times):
    if not times:
        return f"{name}: n=0 median_ms=n/a p95_ms=n/a"
    p95 = times[math.ceil(0.95 * len(times)) - 1]
    return f"{name}: n={len(times)} median_ms={statistics.median(times):g} p95_ms={p95:g}"


if __name__ == "__main__":
    statuses, answers = chat_times(sys.stdin)
    if not statuses:
        sys.exit("В журнале нет записей chat")
    print(summary("first_status", statuses))
    print(summary("answer", answers))
