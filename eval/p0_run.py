"""Прогон замороженного корпуса P0 через NLU и nginx учебного Compose."""
import argparse
import hashlib
import json
import math
import re
import statistics
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


CORPUS = Path(__file__).with_name("p0_cases.jsonl")
RUSSIAN = re.compile("[А-Яа-яЁё]")
LOG_ROW = re.compile(r"\b(model=\S+ .+ request_id=\S+|chat .+ request_id=\S+)$")


def request(url, request_id, *, body=None, form=None, bearer=None):
    headers = {"X-Request-ID": request_id}
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(form).encode()
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return urlopen(Request(url, data=body, headers=headers), timeout=10)


def direct(cases, root, batch):
    with request(f"{root}/health", batch) as response:
        if json.load(response)["mode"] != "model":
            raise RuntimeError("Ожидается режим model")
    results = {}
    for case in cases:
        request_id = f"{batch}-n-{case['id']}"
        start = perf_counter()
        with request(f"{root}/v1/classify", request_id, body=payload(case)) as response:
            result = json.load(response)
        if set(result) != {"intent"}:
            raise ValueError("Ответ нарушает контракт v1")
        results[case["id"]] = {
            "request_id": request_id, "intent": result["intent"], "elapsed_ms": elapsed(start),
        }
    return results


def payload(case):
    return {"message": case["message"], "history": case.get("history", [])}


def elapsed(start):
    return round((perf_counter() - start) * 1000, 3)


def route(events, case):
    content = [event for event in events if event["type"] != "status"]
    fields = [
        value
        for event in content
        for value in (event.get("text"), event.get("title"), event.get("summary"),
                      *(row["value"] for row in event.get("rows", [])))
        if isinstance(value, str)
    ]
    row_labels = [
        row["label"] for event in content for row in event.get("rows", [])
        if row["label"] != "Итого"
    ]
    expected_labels = [label for label in case.get("row_labels", []) if label != "Итого"]
    exact = {}
    if "exact_rows" in case:
        cards = [event for event in content if event["type"] == "card"]
        card_rows = [row for card in cards for row in card["rows"]]
        card_text = " ".join(
            value for card in cards
            for value in (card["title"], *(row["value"] for row in card["rows"]))
        )
        card_dates = sorted(set(re.findall(r"\b\d{2}\.\d{2}\.\d{4}\b", card_text)),
                            key=lambda value: value.split(".")[::-1])
        service_ids = [b["service_id"] for card in cards for b in card.get("buttons", [])
                       if b["kind"] == "service"]
        exact = {"card_rows": card_rows, "card_dates": card_dates, "service_ids": service_ids,
                 "matched_card": (card_rows == case["exact_rows"] and card_dates == case["dates"]
                                  and service_ids == case["service_ids"])}
    return {
        **exact,
        "events": [event["type"] for event in events],
        "route": [event["type"] for event in content],
        "buttons": [button["kind"] for event in content for button in event.get("buttons", [])],
        "matched_text": any(case["text"].casefold() in field.casefold() for field in fields),
        "matched_rows": "row_labels" not in case or row_labels == expected_labels,
        "russian_text": any(RUSSIAN.search(field) for field in fields),
    }


def chats(cases, root, batch):
    tokens, results = {}, {}
    for case in cases:
        profile = case["profile"]
        request_id = f"{batch}-c-{case['id']}"
        if profile not in tokens:
            form = {"grant_type": "password", "username": str(9000000000 + profile), "password": "motiv2026"}
            with request(f"{root}/oauth/token", f"{batch}-login", form=form) as response:
                tokens[profile] = json.load(response)["access_token"]
        events = []
        first_status = first_content = None
        start = perf_counter()
        with request(f"{root}/chat", request_id, body=payload(case), bearer=tokens[profile]) as response:
            if response.headers.get("X-Request-ID") != request_id:
                raise ValueError("nginx или агент потерял идентификатор запроса")
            if response.headers.get_content_type() != "text/event-stream":
                raise ValueError("Ожидается поток SSE")
            for line in response:
                if line.startswith(b"data: "):
                    event = json.loads(line[6:])
                    events.append(event)
                    if event["type"] == "status" and first_status is None:
                        first_status = elapsed(start)
                    elif event["type"] != "status" and first_content is None:
                        first_content = elapsed(start)
        results[case["id"]] = {
            "request_id": request_id, "elapsed_ms": elapsed(start), "first_status_ms": first_status,
            "first_content_ms": first_content, **route(events, case),
        }
    return results


def container_logs(project, service, batch):
    result = subprocess.run(
        ["docker", "logs", f"{project}-{service}-1"], check=True, capture_output=True,
        encoding="utf-8", errors="replace",
    )
    logs = {}
    for line in (result.stdout + result.stderr).splitlines():
        match = LOG_ROW.search(line)
        if match is None:
            continue
        fields = dict(field.split("=", 1) for field in match[1].removeprefix("chat ").split())
        request_id = fields.pop("request_id")
        if request_id.startswith(batch + "-"):
            logs[request_id] = fields
    return logs


def model_result(log, intent):
    if log is None:
        return None
    outcome = log.get("result")
    status = log["http_status"]
    duration = float(log["duration_ms"])
    if outcome is None:
        if status == "200":
            outcome = "valid" if intent != "unclear" else "ambiguous_200"
        elif status != "None":
            outcome = "http_fallback"
        else:
            outcome = "possible_timeout" if duration >= 2990 else "unknown_fallback"
    values = {"result": outcome, "http_status": status, "duration_ms": duration, "model": log["model"]}
    for name in ("prompt_tokens", "completion_tokens"):
        values[name] = None if log[name] == "None" else int(log[name])
    cost = log.get("cost_rub", "None")
    values["cost_rub"] = None if cost == "None" else cost
    return values


def scores(rows, key, labels):
    expected = Counter(row["expected_intent"] for row in rows)
    predicted = Counter(row[key].get("intent") for row in rows)
    hits = Counter(row["expected_intent"] for row in rows if row[key].get("intent") == row["expected_intent"])
    return round(statistics.mean(2 * hits[label] / (expected[label] + predicted[label]) for label in labels), 4)


def latency(values, budget=None):
    ordered = sorted(value for value in values if value is not None)
    if not ordered:
        return {"n": 0}
    result = {"n": len(ordered), "p50": statistics.median(ordered),
              "p95": ordered[math.ceil(.95 * len(ordered)) - 1], "max": ordered[-1]}
    if budget is not None:
        result["over_budget"] = sum(value > budget for value in ordered)
    return result


def aggregate(rows, key):
    data = [row[key] for row in rows]
    models = [part["model"] for part in data if part["model"] is not None]
    missing_logs = sum(part["model"] is None and (key == "classify" or part["nlu_ms"] is not None)
                       for part in data)
    billed = [Decimal(model["cost_rub"]) for model in models if model["cost_rub"] is not None]
    estimated = [
        model for model in models
        if model["cost_rub"] is None and model["prompt_tokens"] is not None and model["completion_tokens"] is not None
    ]
    estimates = [
        Decimal(sum(model["prompt_tokens"] * input_rate + model["completion_tokens"] * output_rate
                    for model in estimated)) / 1_000_000
        for input_rate, output_rate in ((8, 60), (12, 72))
    ]
    outcomes = Counter(model["result"] for model in models)
    return {
        "total": len(rows), "model_calls_logged": len(models),
        "expected_model_calls": len(models) + missing_logs,
        "missing_model_log": missing_logs,
        "agent_routed_without_nlu": len(rows) - len(models) - missing_logs,
        "valid_under_3s_minimum": sum(row["result"] == "valid" and row["duration_ms"] <= 3000 for row in models),
        "valid_under_3s_ambiguous": sum(row["result"] == "ambiguous_200" and row["duration_ms"] <= 3000 for row in models),
        "model_outcomes": outcomes,
        "model_ms": latency((row["duration_ms"] for row in models), 3000),
        "prompt_tokens_known": sum(row["prompt_tokens"] or 0 for row in models),
        "completion_tokens_known": sum(row["completion_tokens"] or 0 for row in models),
        "billed_calls": len(billed),
        "reported_cost_rub": str(sum(billed, Decimal(0))),
        "estimated_calls": len(estimated),
        "estimated_cost_rub_min": str(estimates[0]),
        "estimated_cost_rub_max": str(estimates[1]),
        "cost_unknown": len(models) - len(billed) - len(estimated) + missing_logs,
        "token_usage_unknown": sum(model["prompt_tokens"] is None or model["completion_tokens"] is None
                                   for model in models) + missing_logs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="motiv-rinat-p0")
    parser.add_argument("--nlu", default="http://127.0.0.1:19301")
    parser.add_argument("--web", default="http://127.0.0.1:19300")
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    corpus = args.corpus.read_text("utf-8-sig")
    cases = [json.loads(line) for line in corpus.splitlines()]
    if args.repeats > 1:
        cases = [{**case, "id": f"{case['id']}-r{repeat}", "case_id": case["id"]}
                 for repeat in range(1, args.repeats + 1) for case in cases]
    batch = f"p0-{uuid4().hex[:12]}"
    started_at = datetime.now(timezone.utc).isoformat()
    with ThreadPoolExecutor(2) as pool:
        classification = pool.submit(direct, cases, args.nlu, batch)
        chat = pool.submit(chats, cases, args.web, batch)
        class_results, chat_results = classification.result(), chat.result()
    nlu_logs = container_logs(args.project, "nlu", batch)
    agent_logs = container_logs(args.project, "agent", batch)
    rows = []
    for case in cases:
        case_id = case["id"]
        classified, chatted = class_results[case_id], chat_results[case_id]
        agent = agent_logs[chatted["request_id"]]
        chatted["intent"] = agent["intent"]
        chatted["nlu_ms"] = None if agent["nlu_ms"] == "None" else float(agent["nlu_ms"])
        chatted["route_match"] = (
            chatted["events"][0] == "status" and chatted["route"] == case["route"]
            and chatted["buttons"] == case["buttons"] and chatted["matched_text"]
            and chatted["matched_rows"] and chatted["russian_text"] and chatted.get("matched_card", True)
        )
        for part in (classified, chatted):
            part["model"] = model_result(nlu_logs.get(part["request_id"]), part["intent"])
        rows.append({
            "id": case_id, "case_id": case.get("case_id", case_id), "conversation": case.get("conversation", case_id), "expected_intent": case["intent"],
            "expected_route": case["route"], "expected_buttons": case["buttons"], "cause": case.get("cause"),
            "classify": classified, "chat": chatted,
        })
    labels = sorted({case["intent"] for case in cases})
    causes = {row["cause"] for row in rows if row.get("case_id", row["id"]) in {f"d{i:02}" for i in range(1, 9)}
              and row["chat"]["route_match"]}
    combined = [row["id"] for row in rows if row.get("case_id", row["id"]) in {"d09", "d10"} and row["chat"]["route_match"]]
    result = {
        "revision": args.revision, "started_at": started_at, "corpus_sha256": hashlib.sha256(corpus.encode()).hexdigest(),
        "batch": batch, "labels": labels, "rows": rows, "summary": {
            "classify": aggregate(rows, "classify"),
            "chat": aggregate(rows, "chat"),
            "macro_f1_direct": scores(rows, "classify", labels),
            "macro_f1_chat": scores(rows, "chat", labels),
            "classify_errors": [row["id"] for row in rows if row["expected_intent"] != row["classify"]["intent"]],
            "chat_errors": [row["id"] for row in rows if row["expected_intent"] != row["chat"]["intent"]],
            "online_internet_causes_correct": sorted(causes),
            "combined_profiles_correct": combined,
            "route_errors": [row["id"] for row in rows if not row["chat"]["route_match"]],
            "nlu_client_ms": latency((row["classify"]["elapsed_ms"] for row in rows), 3500),
            "nlu_at_agent_ms": latency((row["chat"]["nlu_ms"] for row in rows), 3500),
            "chat_first_status_ms": latency(row["chat"]["first_status_ms"] for row in rows),
            "chat_first_content_ms": latency((row["chat"]["first_content_ms"] for row in rows), 5000),
            "chat_complete_ms": latency((row["chat"]["elapsed_ms"] for row in rows), 5000),
        },
    }
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
