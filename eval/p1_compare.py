"""Замер классификаторов P1 и повторное воспроизведение маршрутов учебного агента."""
import argparse
import asyncio
import math
import hashlib
import json
import logging
import os
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from time import perf_counter

import httpx

from contracts.chat import ChatRequest, Intent
from dev.stand.main import app as stand_app
from eval.intent_f1 import load, macro_f1, to_id
from eval.p0_run import CORPUS, elapsed, latency, model_result, payload, route, scores
from eval.p1_nginx import route_matches
from services.agent.main import events
from services.nlu import main as nlu

LABELS = Path(__file__).with_name("p1_labels.csv")
MODELS = ("qwen4-35b-a3b", "qwen3.6-35b-a3b")


class ModelLog(logging.Handler):
    """Забирает структурированную запись NLU без текста запроса."""

    def emit(self, record):
        if record.msg.startswith("model=%s "):
            fields = dict(field.split("=", 1) for field in record.getMessage().split())
            self.fields = fields


async def live_results(cases, model):
    os.environ["LLM_MODEL"] = model
    log = ModelLog()
    level = nlu.log.level
    nlu.log.setLevel(logging.INFO)
    nlu.log.addHandler(log)
    settings = {}

    async def capture_settings(request):
        if not settings:
            data = json.loads(request.content)
            settings.update({key: data[key] for key in ("temperature", "reasoning", "max_tokens") if key in data})

    try:
        async with nlu.lifespan(nlu.app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=nlu.app), base_url="http://nlu"
        ) as client:
            nlu.app.state.client.event_hooks["request"].append(capture_settings)
            result = {}
            for case in cases:
                log.fields = None
                start = perf_counter()
                response = await client.post("/v1/classify", json=payload(case),
                                             headers={"X-Request-ID": f"p1-{case['id']}"})
                response.raise_for_status()
                classification = response.json()
                result[case["id"]] = {
                    "classification": classification,
                    "elapsed_ms": elapsed(start),
                    "model": model_result(log.fields, classification["intent"]),
                }
        return result, {"timeout_s": nlu.MODEL_TIMEOUT, **settings}
    finally:
        nlu.log.removeHandler(log)
        nlu.log.setLevel(level)


async def replay(cases, predictions):
    """Сравнивает реальные SSE-события агента на вымышленных профилях."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=stand_app), base_url="http://stand"
    ) as stand:
        output = {}
        tokens = {}
        for case in cases:
            profile = case["profile"]
            if profile not in tokens:
                response = await stand.post("/oauth/token", auth=("demo", "demo"), data={
                    "grant_type": "password", "username": str(9000000000 + profile),
                    "password": "motiv2026",
                })
                response.raise_for_status()
                tokens[profile] = "Bearer " + response.json()["access_token"]
            classification = predictions[case["id"]]["classification"]
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json=classification))
            async with httpx.AsyncClient(transport=transport, base_url="http://nlu/") as client:
                body = ChatRequest.model_validate(payload(case))
                received = [event async for event in events(body, tokens[profile], stand, client)]
            output[case["id"]] = route_matches(case, route(received, case))
        return output


def summarize(cases, predictions):
    rows = [{"expected_intent": case["intent"], "result": predictions[case["id"]]["classification"]}
            for case in cases]
    gold = [row["expected_intent"] for row in rows]
    predicted = [row["result"]["intent"] for row in rows]
    calls = [row["model"] for row in predictions.values() if row["model"] is not None]
    billed = [Decimal(call["cost_rub"]) for call in calls if call["cost_rub"] is not None]
    return {
        "macro_f1": scores(rows, "result", sorted(set(gold))),
        "selection_macro_f1": round(macro_f1(list(map(to_id, gold)), list(map(to_id, predicted)))[0], 4),
        "errors": {case["id"]: {"expected": expected, "actual": actual}
                   for case, expected, actual in zip(cases, gold, predicted) if actual != expected},
        "latency_ms": latency(row["elapsed_ms"] for row in predictions.values()),
        "model_calls": len(calls),
        "model_outcomes": Counter(call["result"] for call in calls),
        "valid_model_within_3s": sum(call["result"] == "valid" and call["duration_ms"] <= 3000 for call in calls),
        "known_cost_rub": str(sum(billed, Decimal(0))),
        "unknown_cost_calls": len(calls) - len(billed),
    }


SAFE_LOCAL_INTENTS = {
    Intent.BALANCE, Intent.CHARGE_DATE, Intent.INTERNET_DOWN, Intent.NO_SIGNAL,
    Intent.QUOTA, Intent.SETTINGS, Intent.SLOW_INTERNET, Intent.TARIFF,
}
MULTIPLE_OR_DETAILS = re.compile(r"[^а-яёa-z\s_-]|\b(?:и|или|либо|также|плюс|еще|ещё)\b", re.IGNORECASE)


def normalized(text):
    return " ".join(nlu._clean_question(text).casefold().replace("ё", "е").split())


def verify_splits(rows):
    group_splits, text_splits = {}, {}
    for row in rows:
        split = row["split"]
        if split not in {"train", "validation", "test"} or not row["group_id"]:
            raise ValueError(f"Некорректное разбиение для {row['id']}")
        for seen, key in (
            (group_splits, row["group_id"]),
            (text_splits, normalized(row["text"]).strip(" .!?…")),
        ):
            if key and seen.setdefault(key, split) != split:
                raise ValueError(f"Группа или дубликат пересекают части выборки: {row['id']}")


def load_selection(messages):
    labels = load(LABELS)
    source = load(messages)
    texts = {row["id"]: row["text"] for row in source}
    if len(texts) != len(source) or len(texts) != len(labels) or texts.keys() != {row["id"] for row in labels}:
        raise ValueError("Идентификаторы сообщений и разметки должны совпадать один к одному")
    rows = [{**row, "text": texts[row["id"]]} for row in labels]
    for row in rows:
        if to_id(Intent(row["intent"]).value) != int(row["intent_id"]):
            raise ValueError(f"Метки NLU и отбора расходятся: {row['id']}")
    verify_splits(rows)
    return rows


def features(text):
    words = re.findall(r"[а-яa-z]{2,}", normalized(text))
    terms = Counter(words)
    for word in words:
        padded = f" {word} "
        for size in (3, 4):
            terms.update(padded[i:i + size] for i in range(len(padded) - size + 1))
    return terms


class Tfidf:
    """Ближайший обучающий пример по косинусу слов и символьных n-грамм."""

    def __init__(self, rows):
        documents = [features(row["text"]) for row in rows]
        counts = Counter(term for document in documents for term in document)
        self.idf = {term: math.log((1 + len(rows)) / (1 + count)) + 1 for term, count in counts.items()}
        self.examples = [(row["intent"], self.vector(document)) for row, document in zip(rows, documents)]

    def vector(self, terms):
        weighted = {term: (1 + math.log(terms[term])) * self.idf[term]
                    for term in sorted(terms.keys() & self.idf.keys())}
        norm = math.sqrt(sum(weight * weight for weight in weighted.values()))
        return {term: weight / norm for term, weight in weighted.items()}

    def predict(self, question):
        vector = self.vector(features(question))
        score, intent = max(
            (sum(weight * example.get(term, 0) for term, weight in vector.items()), intent)
            for intent, example in self.examples
        )
        return (intent, min(score, 1.0)) if score > 0 else (Intent.UNCLEAR.value, 0.0)


def local_candidate(message, history, predicted, similarity):
    question = normalized(message)
    if (history or len(question) > 80 or nlu._FOLLOW_UP.match(question)
            or MULTIPLE_OR_DETAILS.search(question.rstrip(" .!?…"))):
        return None
    intent = nlu.local_intent(question)
    if intent in SAFE_LOCAL_INTENTS and intent.value == predicted:
        return similarity
    return None


def calibrate(examples):
    """Выбирает максимальное покрытие без ошибок и с пятью независимыми группами."""
    scores = sorted({score for _, _, _, score in examples})
    for threshold in scores:
        accepted = [(group, gold == predicted) for group, gold, predicted, score in examples if score >= threshold]
        groups = {group for group, _ in accepted}
        if len(groups) >= 5 and all(correct for _, correct in accepted):
            return {"threshold": threshold, "accepted": len(accepted), "groups": len(groups), "precision": 1.0}
    return {"threshold": None, "accepted": 0, "groups": 0, "precision": None}


def local_results(cases, predict: Callable):
    result = {}
    for case in cases:
        start = perf_counter()
        intent, similarity = predict(case)
        result[case["id"]] = {"classification": {"intent": intent}, "elapsed_ms": elapsed(start),
                              "similarity": similarity, "model": None}
    return result


def rule_prediction(case):
    question = nlu._clean_question(case["message"])
    if not question or nlu._VAGUE_FOLLOW_UP.fullmatch(question.strip(" .,!?:…")):
        return Intent.UNCLEAR.value, None
    body = ChatRequest.model_validate(payload(case))
    return nlu._classify_locally(question, nlu._previous_topic(question, body)).value, None


def cascade_results(cases, baseline, tfidf, calibration):
    accepted, result = [], {}
    threshold = calibration["threshold"]
    for case in cases:
        case_id = case["id"]
        start = perf_counter()
        local = tfidf[case_id]
        intent = local["classification"]["intent"]
        score = local_candidate(case["message"], case.get("history", []), intent, local["similarity"])
        overhead = local["elapsed_ms"] + elapsed(start)
        if threshold is not None and score is not None and score >= threshold:
            accepted.append(case_id)
            result[case_id] = {**local, "elapsed_ms": overhead, "classification": {
                "intent": intent, "confidence": calibration["precision"],
            }}
        else:
            model = baseline[case_id]
            result[case_id] = {**model, "elapsed_ms": model["elapsed_ms"] + overhead}
    return result, accepted


def selection_candidates(rows, tfidf):
    for row in rows:
        intent, similarity = tfidf.predict(row["text"])
        score = local_candidate(row["text"], [], intent, similarity)
        if score is not None:
            yield row, intent, score


def load_synthetic():
    return [json.loads(line) for line in CORPUS.read_text(encoding="utf-8").splitlines()]


def corpus_hash():
    return hashlib.sha256(CORPUS.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


async def acquire(args):
    cases = load_synthetic()
    if args.live:
        if not os.getenv("LLM_API_KEY") or httpx.URL(os.getenv("LLM_BASE_URL", "")).host != "api.aitunnel.ru":
            raise SystemExit("Для живого замера задайте LLM_API_KEY и адрес AITUNNEL в LLM_BASE_URL")
        result = {
            "revision": args.revision,
            "date_utc": datetime.now(timezone.utc).date().isoformat(),
            "corpus_sha256": corpus_hash(),
            "models": {},
            "model_settings": {},
        }
        for model in MODELS:
            result["models"][model], result["model_settings"][model] = await live_results(cases, model)
            args.live.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


async def compare(args):
    cases = load_synthetic()
    live = json.loads(args.predictions.read_text(encoding="utf-8"))
    case_ids = {case["id"] for case in cases}
    if (live["corpus_sha256"] != corpus_hash() or set(live["models"]) != set(MODELS)
            or any(set(predictions) != case_ids for predictions in live["models"].values())):
        raise ValueError("Ожидаются результаты двух моделей на том же синтетическом корпусе")
    rows = load_selection(args.messages)
    train = [row for row in rows if row["split"] == "train"]
    validation = [row for row in rows if row["split"] == "validation"]
    test = [row for row in rows if row["split"] == "test"]
    train_texts = {normalized(row["text"]).strip(" .!?…") for row in train}
    if any(normalized(case["message"]).strip(" .!?…") in train_texts for case in cases):
        raise ValueError("В синтетическом корпусе найден дубликат обучающего сообщения")
    tfidf = Tfidf(train)

    examples = [(row["group_id"], row["intent"], intent, score)
                for row, intent, score in selection_candidates(validation, tfidf)]
    calibration = {**calibrate(examples), "eligible": len(examples), "validation_size": len(validation)}
    threshold = calibration["threshold"]
    accepted_test = [(row, intent) for row, intent, score in selection_candidates(test, tfidf)
                     if threshold is not None and score >= threshold]
    test_gate = {
        "size": len(test), "accepted": len(accepted_test),
        "groups": len({row["group_id"] for row, _ in accepted_test}),
        "errors": [row["id"] for row, intent in accepted_test if intent != row["intent"]],
    }
    offline = [{**row, "message": row["text"]} for row in test]
    local_metrics = {}
    for name, predict in (("rules", rule_prediction), ("tfidf", lambda case: tfidf.predict(case["message"]))):
        measured = local_results(offline, predict)
        local_metrics[name] = summarize(offline, measured)

    systems = {
        "rules": local_results(cases, rule_prediction),
        "tfidf": local_results(cases, lambda case: tfidf.predict(case["message"])),
        **live["models"],
    }
    metrics = {}
    for name, predictions in systems.items():
        metrics[name] = summarize(cases, predictions)
        routed = await replay(cases, predictions)
        metrics[name]["route_errors"] = [case_id for case_id, matched in routed.items() if not matched]
    selected = max(MODELS, key=lambda name: (
        metrics[name]["macro_f1"], -len(metrics[name]["route_errors"]), metrics[name]["valid_model_within_3s"],
        -metrics[name]["latency_ms"]["p95"], -Decimal(metrics[name]["known_cost_rub"]),
    ))
    baseline = systems[selected]
    cascade, accepted = cascade_results(cases, baseline, systems["tfidf"], calibration)
    cascade_metrics = summarize(cases, cascade)
    routed = await replay(cases, cascade)
    cascade_metrics["route_errors"] = [case_id for case_id, matched in routed.items() if not matched]
    changed = [case_id for case_id in accepted if any(
        cascade[case_id]["classification"].get(field) != baseline[case_id]["classification"].get(field)
        for field in ("intent", "entities", "secondary_intent")
    )]
    base = metrics[selected]
    saved = base["model_calls"] - cascade_metrics["model_calls"]
    enabled = (
        test_gate["groups"] >= 5 and not test_gate["errors"] and bool(accepted) and not changed
        and cascade_metrics["route_errors"] == base["route_errors"]
        and (saved > 0 or cascade_metrics["latency_ms"]["p95"] < base["latency_ms"]["p95"])
    )
    report = {
        "revision": live["revision"], "date_utc": live["date_utc"], "synthetic_corpus_sha256": corpus_hash(),
        "selection_corpus_sha256": hashlib.sha256(args.messages.read_bytes()).hexdigest(),
        "selection_labels_sha256": hashlib.sha256(LABELS.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "comparison_source_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "selection_test": local_metrics, "synthetic_comparison": metrics,
        "selected_model": selected, "calibration": calibration,
        "cascade": {"selection_test": test_gate, "accepted": accepted, "changed_model_fields": changed,
                    "model_calls_saved": saved,
                    "eligible_for_rollout": enabled, **cascade_metrics},
    }
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_subparsers(dest="command", required=True)
    live = mode.add_parser("live", help="замер AITUNNEL только на синтетических обращениях")
    live.add_argument("--revision", required=True)
    live.add_argument("--live", type=Path, required=True)
    offline = mode.add_parser("compare", help="локальный TF-IDF, калибровка и сравнение маршрутов")
    offline.add_argument("--messages", type=Path, required=True)
    offline.add_argument("--predictions", type=Path, required=True)
    offline.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(acquire(args) if args.command == "live" else compare(args))


if __name__ == "__main__":
    main()
