"""Сквозной замер P1 в учебном Compose с проверкой ответов провайдера по журналам."""
import argparse
import hashlib
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from eval.p0_run import CORPUS, chats, container_logs, latency, model_result, request, scores


def route_matches(case, evaluation):
    return (
        evaluation["events"][:1] == ["status"] and evaluation["route"] == case["route"]
        and evaluation["buttons"] == case["buttons"] and evaluation["matched_text"]
        and evaluation["matched_rows"] and evaluation["russian_text"] and evaluation.get("matched_card", True)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:19300")
    parser.add_argument("--nlu", default="http://127.0.0.1:19301")
    parser.add_argument("--project", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    batch = f"p1-{uuid4().hex[:12]}"
    with request(f"{args.nlu.rstrip('/')}/health", batch) as response:
        if json.load(response)["mode"] != "model":
            raise RuntimeError("Ожидается NLU в режиме model")
    corpus = CORPUS.read_bytes().replace(b"\r\n", b"\n")
    cases = [json.loads(line) for line in corpus.splitlines()]
    results = chats(cases, args.url.rstrip("/"), batch)
    nlu_logs = container_logs(args.project, "nlu", batch)
    agent_logs = container_logs(args.project, "agent", batch)
    calls, bypassed, route_errors, labels = {}, [], [], []
    for case in cases:
        case_id = case["id"]
        row = results[case_id]
        request_id = row["request_id"]
        agent = agent_logs[request_id]
        labels.append({"expected_intent": case["intent"], "actual": {"intent": agent["intent"]}})
        if not route_matches(case, row):
            route_errors.append(case_id)
        if agent["nlu_ms"] == "None":
            bypassed.append(case_id)
            continue
        call = model_result(nlu_logs.get(request_id), agent["intent"])
        if call is None or call["model"] != args.model:
            raise RuntimeError(f"Для {case_id} не подтверждена модель {args.model} в журнале NLU")
        calls[case_id] = call
    if not calls:
        raise RuntimeError("Журнал NLU не подтвердил ни одного вызова модели")

    billed = [Decimal(call["cost_rub"]) for call in calls.values() if call["cost_rub"] is not None]
    cause_ids = {f"d{i:02}" for i in range(1, 9)}
    report = {
        "revision": args.revision,
        "corpus_sha256": hashlib.sha256(corpus).hexdigest(),
        "batch": batch,
        "model": args.model,
        "model_outcomes": Counter(call["result"] for call in calls.values()),
        "valid_model_within_3s": sum(call["result"] == "valid" and call["duration_ms"] <= 3000
                                     for call in calls.values()),
        "known_cost_rub": str(sum(billed, Decimal(0))),
        "unknown_cost_calls": len(calls) - len(billed),
        "agent_routed_without_nlu": bypassed,
        "macro_f1": scores(labels, "actual", sorted({case["intent"] for case in cases})),
        "route_errors": route_errors,
        "internet_causes_correct": [case["cause"] for case in cases
                                    if case["id"] in cause_ids and case["id"] not in route_errors],
        "first_status_ms": latency(row["first_status_ms"] for row in results.values()),
        "first_content_ms": latency(row["first_content_ms"] for row in results.values()),
        "chat_ms": latency((row["elapsed_ms"] for row in results.values()), 5000),
    }
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
