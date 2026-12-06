"""Macro-F1 распознавания намерений на 150 размеченных сообщениях отборочного этапа.

Считает так же, как жюри: F1 для каждого из 16 классов (15 намерений и 0), затем среднее.
Метки off_topic, unclear и other_support считаются классом 0.

Запуск:
  python -m eval.intent_f1 --local                      # локальная заглушка NLU, без сети
  python -m eval.intent_f1 --url http://localhost:8001  # работающий NLU (порт из compose.local.yml)
  python -m eval.intent_f1 --url ... --errors           # плюс список ошибок
"""
import argparse
import asyncio
import csv
import json
import sys
import time
from collections import Counter
from pathlib import Path

DATA = Path(__file__).with_name("data") / "intents_selection.csv"
TO_ID = {
    "off_topic": 0, "unclear": 0, "other_support": 0,
    "internet_down": 1, "tariff": 2, "no_signal": 3, "charge_dispute": 4, "payment_missing": 5,
    "number_block": 6, "slow_internet": 7, "change_tariff": 8, "deactivate_service": 9, "roaming": 10,
    "settings": 11, "charge_date": 12, "quota": 13, "activate_service": 14, "balance": 15,
}


def load(path: Path = DATA) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def to_id(intent: object) -> int | None:
    return TO_ID.get(intent) if isinstance(intent, str) else None


def macro_f1(gold: list[int], pred: list[int | None]) -> tuple[float, dict[int, float]]:
    per_class = {}
    for label in range(16):
        tp = sum(g == label and p == label for g, p in zip(gold, pred))
        fp = sum(g != label and p == label for g, p in zip(gold, pred))
        fn = sum(g == label and p != label for g, p in zip(gold, pred))
        per_class[label] = 0.0 if tp == 0 else 2 * tp / (2 * tp + fp + fn)
    return sum(per_class.values()) / 16, per_class


def predict_local(rows: list[dict]) -> list[str]:
    from services.nlu.main import local_intent
    return [str(local_intent(row["text"]).value) for row in rows]


async def predict_remote(rows: list[dict], url: str, concurrency: int) -> tuple[list[str | None], list[float]]:
    import httpx

    semaphore = asyncio.Semaphore(concurrency)
    times = [0.0] * len(rows)

    async def one(client, index, row):
        async with semaphore:
            start = time.perf_counter()
            try:
                response = await client.post("/v1/classify", json={"message": row["text"], "history": []},
                                             headers={"X-Request-ID": f"eval-{row['id']}"})
                response.raise_for_status()
                payload = response.json()
                intent = payload.get("intent") if isinstance(payload, dict) else None
                if response.headers.get("X-NLU-Result", "valid") != "valid" or to_id(intent) is None:
                    intent = None
            except (httpx.HTTPError, ValueError):
                intent = None
            times[index] = (time.perf_counter() - start) * 1000
            return intent

    async with httpx.AsyncClient(base_url=url.rstrip("/"), timeout=15) as client:
        predictions = await asyncio.gather(*(one(client, i, row) for i, row in enumerate(rows)))
    return list(predictions), times


def report(rows: list[dict], predictions: list[str | None], show_errors: bool) -> float:
    gold = [int(row["intent_id"]) for row in rows]
    pred = [to_id(p) for p in predictions]
    score, per_class = macro_f1(gold, pred)
    accuracy = sum(g == p for g, p in zip(gold, pred)) / len(rows)
    print(f"corpus={DATA.name} messages={len(rows)} technical_errors={pred.count(None)} "
          f"macro_f1={score:.3f} accuracy={accuracy:.3f} target=0.85")
    counts = Counter(gold)
    for label in range(16):
        name = ("0 (нет темы)" if label == 0 else next(k for k, v in TO_ID.items() if v == label))
        print(f"  {label:>2} {name:<20} n={counts[label]:>3} f1={per_class[label]:.2f}")
    if show_errors:
        for row, g, p in zip(rows, gold, pred):
            if g != p:
                actual = "техническая ошибка" if p is None else p
                print(f"  {row['id']} ждали {g}, получили {actual}")
    return score


def main() -> None:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local", action="store_true")
    mode.add_argument("--url")
    parser.add_argument("--errors", action="store_true")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--json", help="сохранить предсказания в файл")
    args = parser.parse_args()

    rows = load()
    if args.local:
        predictions, times = predict_local(rows), []
    else:
        predictions, times = asyncio.run(predict_remote(rows, args.url, args.concurrency))
    report(rows, predictions, args.errors)
    if times:
        ordered = sorted(times)
        print(f"latency_ms median={ordered[len(ordered) // 2]:.0f} p95={ordered[int(len(ordered) * 0.95) - 1]:.0f}")
    if args.json:
        Path(args.json).write_text(json.dumps(dict(zip((r["id"] for r in rows), predictions)), ensure_ascii=False),
                                   encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
