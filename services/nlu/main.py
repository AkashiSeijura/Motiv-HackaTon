"""Классификация намерения. Выход модели всегда проверяется по общему перечислению."""
import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from math import isfinite
from time import perf_counter

import httpx
from fastapi import FastAPI, Request

from contracts.chat import ChatRequest, Classification, Intent


log = logging.getLogger("uvicorn.error")
MODEL_TIMEOUT = 3
PROMPT = """Определи намерение абонента Мотива по последней реплике на любом языке.
История помогает понять уточнение, если реплика зависит от контекста.
Прочитай все просьбы в реплике независимо от их порядка и языка. К поддержке относятся
вопросы, для ответа на которые важны услуги оператора, мобильная сеть или данные абонента.
Совпадение отдельных слов с терминами связи само по себе не определяет тематику.
Если таких вопросов нет, выбери off_topic для явно посторонней темы. Если есть,
отбрось посторонние просьбы и выбери самую конкретную метку для вопроса по связи.
Используй other_support только если понятный вопрос по связи не подходит ни под одну
конкретную метку.
Ответ — ровно одна метка:
internet_down — мобильные данные совсем не работают, в том числе после поездки или проверки APN;
slow_internet — мобильные данные работают, но медленно;
no_signal — нет сотового сигнала или возможности звонить из-за отсутствия сети;
roaming — условия и работа связи за пределами домашнего региона, тарифы за границей;
settings — как настроить телефон, APN или режим модема;
tariff — текущий тариф, его название, состав и условия;
change_tariff — как сменить тариф или просьба перейти на другой;
quota — остаток включённых ГБ, минут или SMS;
balance — сколько денег сейчас на счёте;
charge_date — дата будущего списания абонплаты;
charge_dispute — причина или детали уже совершённого списания, оспаривание, возврат денег;
payment_missing — пополнение не зачислено или нужно проверить статус пополнения;
number_block — заблокировать, проверить блокировку или разблокировать номер/SIM;
activate_service — подключить услугу, подписку или дополнительный пакет;
deactivate_service — отключить услугу или отказаться от подписки;
other_support — понятный вопрос по связи вне списка, например перенос номера или переоформление;
off_topic — явно посторонняя тема без вопроса по связи;
unclear — неясно, что случилось или что проверить, включая просьбу позвать специалиста без причины.
Не выводи пояснения, кавычки, разметку или JSON."""


@asynccontextmanager
async def lifespan(app: FastAPI):
    base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    model = os.getenv("LLM_MODEL", "")
    if bool(base) != bool(model):
        raise RuntimeError("Укажите одновременно LLM_BASE_URL и LLM_MODEL")
    key = os.getenv("LLM_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    app.state.model = model
    async with httpx.AsyncClient(base_url=base, headers=headers, timeout=MODEL_TIMEOUT) as client:
        app.state.client = client
        yield


app = FastAPI(title="Мотив · распознавание намерения", lifespan=lifespan)


def local_intent(message: str) -> Intent:
    """Детерминированные примеры для разработки без провайдера."""
    text = " ".join(message.casefold().replace("ё", "е").split())
    if re.search(r"\b(?:когда|какого числа|дата)\b.{0,30}\b(?:спиш\w*|списыва\w*|списание)\b", text):
        return Intent.CHARGE_DATE
    if re.search(r"\b(?:подключи(?:те|ть)?|активируй(?:те)?)\b", text):
        return Intent.ACTIVATE_SERVICE
    if re.search(r"\b(?:отключи(?:те|ть)?|деактивируй(?:те)?)\b", text):
        return Intent.DEACTIVATE_SERVICE
    examples = (
        (Intent.NUMBER_BLOCK, ("заблокир", "разблокир", "сменить статус номера", "номер заблокирован")),
        (Intent.OTHER_SUPPORT, ("перенести номер", "перенос номера", "корректировка баланса")),
        (Intent.CHARGE_DISPUTE, ("возврат", "верните", "вернуть деньги", "возмест", "оспор")),
        (Intent.CHARGE_DATE, ("следующее списание", "дата списания", "когда абонплата")),
        (Intent.PAYMENT_MISSING, ("платеж не зачисл", "не пришел платеж", "пополнение не пришло")),
        (Intent.CHARGE_DISPUTE, ("списа", "списыва", "сняли деньги", "удержали деньги")),
        (Intent.INTERNET_DOWN, (
            "не работает интернет", "интернет не работает", "не работает инет", "нет интернета",
            "пропал интернет", "интернет пропал", "интернет не грузит", "не грузит интернет",
        )),
        (Intent.SLOW_INTERNET, ("медленный интернет", "тормозит интернет", "интернет тормозит")),
        (Intent.NO_SIGNAL, ("нет связи", "нет сигнала", "телефон не ловит сеть")),
        (Intent.CHANGE_TARIFF, ("сменить тариф", "поменять тариф", "перейти на тариф")),
        (Intent.SETTINGS, ("настройки модема", "настройки apn", "настроить apn", "как включить режим модема")),
        (Intent.QUOTA, (
            "осталось гб", "остаток пакета", "осталось гигабайт", "сколько гигабайт",
            "осталось минут", "сколько минут", "остаток минут", "осталось sms", "осталось смс",
            "сколько sms", "сколько смс",
        )),
        (Intent.BALANCE, ("баланс", "сколько денег")),
        (Intent.TARIFF, ("тариф",)),
        (Intent.ROAMING, ("роуминг",)),
        (Intent.OFF_TOPIC, ("погод", "фильм", "кино")),
    )
    for intent, fragments in examples:
        if any(part in text for part in fragments):
            return intent
    return Intent.UNCLEAR


@app.post("/v1/classify")
async def classify(body: ChatRequest, request: Request) -> Classification:
    if not request.app.state.model:
        return Classification(intent=local_intent(body.message))

    messages = [{"role": "system", "content": PROMPT}]
    messages.extend(turn.model_dump() for turn in body.history[-8:])
    messages.append({"role": "user", "content": body.message})
    client = request.app.state.client
    model = request.app.state.model
    payload = {"model": model, "messages": messages, "temperature": 0}
    if client.base_url.host == "api.aitunnel.ru" and model == "qwen4-35b-a3b":
        payload["reasoning"] = {"effort": "none"}
        payload["max_tokens"] = 32

    start = perf_counter()
    status = None
    outcome = "interrupted"
    usage = {}
    try:
        async with asyncio.timeout(MODEL_TIMEOUT):
            response = await client.post("chat/completions", json=payload)
        status = response.status_code
        response.raise_for_status()
        result = response.json()
        if isinstance(result, dict) and isinstance(result.get("usage"), dict):
            usage = result["usage"]
        content = result["choices"][0]["message"]["content"]
        intent = Intent(content.strip())
        outcome = "valid"
    except (httpx.TimeoutException, TimeoutError):
        outcome = "timeout_fallback"
        intent = local_intent(body.message)
    except httpx.HTTPStatusError:
        outcome = "http_fallback"
        intent = local_intent(body.message)
    except httpx.RequestError:
        outcome = "transport_fallback"
        intent = local_intent(body.message)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        outcome = "invalid"
        intent = Intent.UNCLEAR
    finally:
        request_id = request.headers.get("X-Request-ID", "")
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        cost = usage.get("cost_rub")
        if type(cost) not in (int, float) or cost < 0 or (type(cost) is float and not isfinite(cost)):
            cost = None
        log.info("model=%s http_status=%s result=%s duration_ms=%.3f "
                 "prompt_tokens=%s completion_tokens=%s cost_rub=%s request_id=%s",
                 model, status, outcome, (perf_counter() - start) * 1000,
                 prompt_tokens if type(prompt_tokens) is int and prompt_tokens >= 0 else None,
                 completion_tokens if type(completion_tokens) is int and completion_tokens >= 0 else None,
                 cost, request_id if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", request_id) else "-")
    return Classification(intent=intent)


@app.get("/health")
async def health(request: Request):
    return {"ok": True, "mode": "model" if request.app.state.model else "local"}
