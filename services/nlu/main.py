"""Классификация намерения. Выход модели всегда проверяется по общему перечислению."""
import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from time import perf_counter

import httpx
from fastapi import FastAPI, Request

from contracts.chat import ChatRequest, Classification, Intent


log = logging.getLogger("uvicorn.error")
MODEL_TIMEOUT = 3
PROMPT = (
    "Определи намерение абонента Мотива по последнему сообщению с учётом истории. "
    "Верни ровно одну метку из списка: " + ", ".join(Intent) + ". "
    "off_topic — явно посторонняя тема, unclear — нужен уточняющий вопрос, "
    "other_support — понятный вопрос по связи вне списка. "
    "В смешанном вопросе выбирай часть про связь. Оспоренное списание или возврат — charge_dispute. "
    "Вопрос о следующем списании абонплаты — charge_date. Перенос номера — other_support. "
    "Блокировка или разблокировка номера — number_block. "
    "Просьба позвать специалиста без описания проблемы — unclear."
)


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
        (Intent.CHARGE_DISPUTE, ("списа", "сняли деньги", "удержали деньги")),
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
    start = perf_counter()
    status = None
    usage = {}
    try:
        async with asyncio.timeout(MODEL_TIMEOUT):
            response = await request.app.state.client.post(
                "chat/completions",
                json={"model": request.app.state.model, "messages": messages, "temperature": 0},
            )
        status = response.status_code
        response.raise_for_status()
        result = response.json()
        if isinstance(result, dict) and isinstance(result.get("usage"), dict):
            usage = result["usage"]
        content = result["choices"][0]["message"]["content"]
        intent = Intent(content.strip())
    except (httpx.HTTPError, TimeoutError):
        intent = local_intent(body.message)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        intent = Intent.UNCLEAR
    finally:
        request_id = request.headers.get("X-Request-ID", "")
        log.info("model=%s http_status=%s duration_ms=%d prompt_tokens=%s completion_tokens=%s request_id=%s",
                 request.app.state.model, status, (perf_counter() - start) * 1000,
                 usage.get("prompt_tokens"), usage.get("completion_tokens"),
                 request_id if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", request_id) else "-")
    return Classification(intent=intent)


@app.get("/health")
async def health(request: Request):
    return {"ok": True, "mode": "model" if request.app.state.model else "local"}
