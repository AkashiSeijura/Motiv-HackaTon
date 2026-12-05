"""Классификация намерения. Выход модели всегда проверяется по общему перечислению."""
import asyncio
import logging
import os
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
    text = message.casefold()
    examples = (
        (Intent.CHARGE_DISPUTE, ("списа", "возврат", "верните")),
        (Intent.INTERNET_DOWN, ("не работает интернет", "не работает инет")),
        (Intent.BALANCE, ("баланс", "сколько денег")),
        (Intent.TARIFF, ("тариф",)),
        (Intent.ROAMING, ("роуминг",)),
        (Intent.QUOTA, ("осталось гб",)),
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
        log.info("model=%s http_status=%s duration_ms=%d prompt_tokens=%s completion_tokens=%s",
                 request.app.state.model, status, (perf_counter() - start) * 1000,
                 usage.get("prompt_tokens"), usage.get("completion_tokens"))
    return Classification(intent=intent)


@app.get("/health")
async def health(request: Request):
    return {"ok": True, "mode": "model" if request.app.state.model else "local"}
