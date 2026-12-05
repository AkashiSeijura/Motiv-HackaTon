"""Классификация намерения. Выход модели всегда проверяется по общему перечислению."""
import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from math import isfinite
from time import perf_counter

import httpx
from fastapi import FastAPI, HTTPException, Request

from contracts.chat import AnswerRequest, AnswerResponse, ChatRequest, Classification, Intent
from services.agent.answer_check import check_answer, number_tokens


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
Верни только JSON: {"intent":"метка","confidence":0.9,"secondary_intent":"метка","entities":{"amount":"10.50","date":"2026-12-05","service":"название"}}. Необязательные поля пропускай, вторую тему связи указывай только если она отличается от первой. Извлекай только явно заявленные сумму, дату и услугу, не придумывай их."""


@asynccontextmanager
async def lifespan(app: FastAPI):
    base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    model = os.getenv("LLM_MODEL", "")
    if model and not base:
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
        (Intent.OTHER_SUPPORT, ("перенести номер", "перенос номера", "корректировка баланса", "другой вопрос по услугам связи")),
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


def _unwrap_json(content: str) -> str:
    match = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(\{.*\})\s*\r?\n```", content, re.DOTALL | re.IGNORECASE)
    return match.group(1) if match else content

@app.post("/v1/classify", response_model_exclude_none=True)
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
        payload["max_tokens"] = 150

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
        choice = result["choices"][0]
        if choice.get("finish_reason") not in (None, "stop"):
            raise ValueError("incomplete")
        content = choice["message"]["content"]
        content = _unwrap_json(content.strip())
        if content.startswith("{"):
            raw = json.loads(content)
            classification = Classification(intent=Intent(raw["intent"]))
            for field in ("confidence", "secondary_intent", "entities"):
                if field in raw:
                    candidate = {**classification.model_dump(exclude_none=True), field: raw[field]}
                    try:
                        classification = Classification.model_validate(candidate)
                    except ValueError:
                        pass
        else:
            classification = Classification(intent=Intent(content))
        intent = classification.intent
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
    return classification if outcome == "valid" else Classification(intent=intent)


ANSWER_PROMPT = """Перепиши только draft простым русским языком в 1–3 предложениях, не более 600 символов.
Верни JSON ровно с одним полем text. В конце поставь точку, вопросительный или восклицательный знак.
Вопрос используй только для тона. Ничего не добавляй. Числа пиши цифрами и только в точном
формате из facts. Facts только подтверждают числа draft: не добавляй из них факты, знак и разделители копируй буквально. Ссылки и домены допускаются только из draft. Не используй эмодзи, обещания,
действия от первого лица и не называй себя оператором или администратором."""


_EXACT_NUMBER = re.compile(
    r"(?<![\w\d])(?:[-−–]\s*|минус\s+)?(?:\d{4}-\d{1,2}-\d{1,2}|"
    r"\d{1,2}\.\d{1,2}\.\d{2,4}|\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[,.]\d+)?|\d+(?:[,.]\d+)?)",
    re.IGNORECASE,
)


def _exact_numbers(text: str) -> list[str]:
    return _EXACT_NUMBER.findall(text)

@app.post("/v1/answer", response_model=AnswerResponse)
async def answer(body: AnswerRequest, request: Request) -> AnswerResponse:
    model = request.app.state.model
    start = perf_counter()
    status = None
    usage = {}
    request_id = request.headers.get("X-Request-ID", "")
    try:
        if not model:
            raise HTTPException(503, "Модель недоступна")
        payload = {
            "model": model, "temperature": 0, "max_tokens": 250,
            "messages": [{"role": "system", "content": ANSWER_PROMPT},
                         {"role": "user", "content": body.model_dump_json()}],
        }
        if request.app.state.client.base_url.host == "api.aitunnel.ru" and model == "qwen4-35b-a3b":
            payload["reasoning"] = {"effort": "none"}
        async with asyncio.timeout(1.8):
            response = await request.app.state.client.post("chat/completions", json=payload)
        status = response.status_code
        response.raise_for_status()
        result = response.json()
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        choice = result["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("incomplete")
        answer = AnswerResponse.model_validate_json(_unwrap_json(choice["message"]["content"].strip()))
        text = answer.text.strip()
        sentences = re.split(r"(?<=[.!?])\s+", text)
        allowed = {token for value in body.facts.values() for token in _exact_numbers(value)}
        if (check_answer(text, body.draft, body.facts) is not None
                or not text.endswith((".", "!", "?"))
                or not 1 <= len(sentences) <= 3
                or any(token not in allowed for token in _exact_numbers(text))
                or re.search(r"\b(?:я|мы)\s+\w+", text, re.IGNORECASE)):
            raise ValueError("unsafe")
        return AnswerResponse(text=text)
    except (httpx.HTTPError, TimeoutError, AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise HTTPException(503, "Модель недоступна") from None
    finally:
        log.info("model=%s http_status=%s duration_ms=%.3f prompt_tokens=%s completion_tokens=%s request_id=%s",
                 model, status, (perf_counter() - start) * 1000,
                 usage.get("prompt_tokens") if type(usage.get("prompt_tokens")) is int else None,
                 usage.get("completion_tokens") if type(usage.get("completion_tokens")) is int else None,
                 request_id if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", request_id) else "-")

@app.get("/health")
async def health(request: Request):
    return {"ok": True, "mode": "model" if request.app.state.model else "local"}
