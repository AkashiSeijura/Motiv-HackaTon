import asyncio
import logging
import os
import re
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import perf_counter
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import HttpUrl, ValidationError

from contracts.chat import AnswerRequest, AnswerResponse, ChatRequest, Classification, Intent
from contracts.events import sse
from services.agent.answer_check import check_answer
from services.agent.router import (
    PROFILELESS_INTENTS,
    answer_facts,
    is_apn_follow_up,
    is_charge_follow_up,
    is_operator_request,
    kb_query,
    proactive_hint,
    profile_status,
    rewritable_message,
    route_intent,
)
from services.agent.rules import APN_QUERY, BALANCE_QUESTION, balance_context, matches_owner, mentioned_numbers
from services.agent.stand import get_profile, search_kb


bearer = HTTPBearer(auto_error=False)
NLU_TIMEOUT = 3.5
CHAT_BUDGET = 5
# Ответ модели ждём не дольше 2 с и только в пределах общего бюджета запроса.
ANSWER_TIMEOUT = 2
# При меньшем остатке бюджета модель не успеет ответить: токены не тратим и сразу показываем текст правил.
ANSWER_MIN_WINDOW = 0.5


def _stand_captcha_url() -> str | None:
    value = os.getenv("STAND_CAPTCHA_URL", "").strip()
    if not value.lower().startswith("https://") or value[8:9] == "/" or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return None
    try:
        url = HttpUrl(value)
    except ValidationError:
        return None
    if url.username is not None or url.password is not None:
        return None
    return value


def _answer_mode(value: str) -> bool:
    mode = value.strip().casefold() or "off"
    if mode not in {"on", "off"}:
        raise RuntimeError("ANSWER_LLM принимает значения on или off")
    return mode == "on"


# Модель переформулирует тексты правил через POST /v1/answer в NLU. Выключено, пока NLU не реализует метод.
ANSWER_LLM = _answer_mode(os.getenv("ANSWER_LLM", "off"))

# Входящий X-Request-ID попадает в журнал, поэтому принимается только такой.
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
log = logging.getLogger("uvicorn.error")
# Абонент не должен получать передачу оператору без объяснения: причина идёт отдельным сообщением перед handoff.
_HANDOFF_REASONS = {
    Intent.CHARGE_DISPUTE: "Оспорить списание или вернуть деньги может только оператор.",
    Intent.PAYMENT_MISSING: "Найти платёж и скорректировать баланс может только оператор.",
    Intent.NUMBER_BLOCK: "Изменить статус номера может только оператор.",
    Intent.NO_SIGNAL: "Причину, по которой нет сети, проверит оператор.",
    Intent.INTERNET_DOWN: "Исправить это из чата не получится, дальше поможет оператор.",
    Intent.SLOW_INTERNET: "Исправить это из чата не получится, дальше поможет оператор.",
}


def handoff_explanation(intent: Intent) -> dict:
    reason = _HANDOFF_REASONS.get(intent, "С этим вопросом поможет оператор.")
    return {"type": "message", "text": f"{reason} Передаю ему ваш вопрос и то, что я уже проверил."}


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with (
        httpx.AsyncClient(base_url=os.environ["STAND_URL"], timeout=10) as stand,
        httpx.AsyncClient(base_url=os.getenv("NLU_URL", "http://nlu:8000"), timeout=NLU_TIMEOUT) as nlu,
    ):
        app.state.stand = stand
        app.state.nlu = nlu
        yield


app = FastAPI(title="Мотив · API чата", lifespan=lifespan)
origins = os.getenv("WEB_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["POST"],
                   allow_headers=["Authorization", "Content-Type", "X-Request-ID"], expose_headers=["X-Request-ID"])


def subscriber(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    if not credentials:
        raise HTTPException(401, "Нужен токен абонента", headers={"WWW-Authenticate": "Bearer"})
    return f"Bearer {credentials.credentials}"


@app.post("/oauth/token")
async def oauth(request: Request):
    """WebView передаёт форму. Учётные данные команды хранятся только на сервере."""
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Ожидается форма OAuth")
    try:
        fields = parse_qs((await request.body()).decode(), max_num_fields=8)
        grant = fields["grant_type"][0]
        required = {"password": ("username", "password"), "refresh_token": ("refresh_token",)}[grant]
        form = {"grant_type": grant, **{key: fields[key][0] for key in required}}
    except (ValueError, KeyError, IndexError):
        raise HTTPException(400, "Некорректная форма OAuth") from None
    try:
        response = await request.app.state.stand.post(
            "/oauth/token", data=form, auth=(os.getenv("CLIENT_ID", ""), os.getenv("CLIENT_SECRET", ""))
        )
    except httpx.HTTPError:
        raise HTTPException(502, "Стенд временно недоступен") from None
    return Response(response.content, status_code=response.status_code, media_type="application/json",
                    headers={"Cache-Control": "no-store"})


async def _classify(body: ChatRequest, nlu: httpx.AsyncClient, deadline: float, request_id: str) -> Classification:
    limit = min(deadline, asyncio.get_running_loop().time() + NLU_TIMEOUT)
    try:
        async with asyncio.timeout_at(limit):
            # NLU пишет этот идентификатор в строку с токенами: так стоимость сопоставляется с запросом агента.
            result = await nlu.post("/v1/classify", json=body.model_dump(), headers={"X-Request-ID": request_id})
            result.raise_for_status()
            return Classification.model_validate(result.json())
    except (httpx.HTTPError, TimeoutError, ValueError):
        return Classification(intent=Intent.UNCLEAR)


@dataclass
class ChatMetrics:
    profile_ms: float | None = None
    nlu_ms: float | None = None
    intent: str | None = None
    route: str = "interrupted"
    request_id: str = field(default_factory=lambda: uuid4().hex)
    # Источник текста сообщения: llm, template (отказ или сбой), timeout, off. Причина — код без текста.
    answer: str | None = None
    answer_reason: str | None = None


async def _rewrite(event: dict, intent: Intent, body: ChatRequest, profile: dict | None, nlu: httpx.AsyncClient,
                   deadline: float, metrics: ChatMetrics) -> dict:
    """Сообщение правил с текстом модели или без изменений, если модель не ответила или ответ не прошёл проверку."""
    loop = asyncio.get_running_loop()
    if deadline - loop.time() < ANSWER_MIN_WINDOW:
        metrics.answer, metrics.answer_reason = "timeout", "no_budget"
        return event
    draft = event["text"]
    facts = answer_facts(intent, profile or {}, event)
    request = AnswerRequest(question=body.message, intent=intent, draft=draft, facts=facts)
    try:
        async with asyncio.timeout_at(min(deadline, loop.time() + ANSWER_TIMEOUT)):
            response = await nlu.post("/v1/answer", json=request.model_dump(mode="json"),
                                      headers={"X-Request-ID": metrics.request_id})
        response.raise_for_status()
        text = AnswerResponse.model_validate(response.json()).text
    except (TimeoutError, httpx.TimeoutException):
        metrics.answer, metrics.answer_reason = "timeout", "nlu_timeout"
        return event
    except httpx.HTTPStatusError as exc:
        metrics.answer, metrics.answer_reason = "template", f"http_{exc.response.status_code}"
        return event
    except httpx.HTTPError:
        metrics.answer, metrics.answer_reason = "template", "unavailable"
        return event
    except ValueError:
        metrics.answer, metrics.answer_reason = "template", "invalid_response"
        return event
    # Проверяем ровно тот текст, который увидит абонент.
    text = unicodedata.normalize("NFC", text).strip()
    reason = check_answer(text, draft, facts)
    if reason is not None:
        metrics.answer, metrics.answer_reason = "template", reason
        return event
    metrics.answer = "llm"
    return {**event, "text": text}


_SECONDARY_TOPICS = {
    Intent.INTERNET_DOWN: "Не работает интернет",
    Intent.TARIFF: "Расскажите о моём тарифе",
    Intent.NO_SIGNAL: "Нет сигнала сети",
    Intent.CHARGE_DISPUTE: "Покажите мои списания",
    Intent.PAYMENT_MISSING: "Платёж не зачислен",
    Intent.NUMBER_BLOCK: "Номер заблокирован",
    Intent.SLOW_INTERNET: "Медленный интернет",
    Intent.CHANGE_TARIFF: "Как сменить тариф",
    Intent.DEACTIVATE_SERVICE: "Отключить услугу",
    Intent.ROAMING: "Расскажите о роуминге",
    Intent.SETTINGS: "Настройки APN",
    Intent.CHARGE_DATE: "Когда следующее списание",
    Intent.QUOTA: "Остаток пакета",
    Intent.ACTIVATE_SERVICE: "Подключить услугу",
    Intent.BALANCE: "Проверить баланс",
    Intent.OTHER_SUPPORT: "Другой вопрос по услугам связи",
}

async def events(body: ChatRequest, authorization: str, stand: httpx.AsyncClient, nlu: httpx.AsyncClient,
                 metrics: ChatMetrics | None = None):
    if metrics is None:
        metrics = ChatMetrics()
    metrics.answer = None if ANSWER_LLM else "off"
    deadline = asyncio.get_running_loop().time() + CHAT_BUDGET
    yield {"type": "status", "label": "Разбираю вопрос…"}

    async def load_profile() -> dict:
        start = perf_counter()
        try:
            async with asyncio.timeout_at(deadline):
                return await get_profile(stand, authorization)
        finally:
            metrics.profile_ms = round((perf_counter() - start) * 1000, 3)

    async def search(query: str) -> tuple[dict, ...]:
        # Справка не должна превращаться в error: при сбое или нехватке времени ответ строится без неё.
        try:
            async with asyncio.timeout_at(deadline):
                return await search_kb(stand, authorization, query)
        except (httpx.HTTPError, TimeoutError, ValueError):
            return ()

    async def load_apn() -> tuple[dict, ...]:
        return await search(APN_QUERY)

    profile = None
    numbers = mentioned_numbers(body.message)
    if numbers:
        profile = await load_profile()
        if not matches_owner(numbers, profile):
            metrics.route = "owner_refusal"
            yield {"type": "message", "text": "Я могу проверить только номер, с которым вы вошли."}
            return

    referenced, confirmation = balance_context(body.message, body.history)
    if confirmation is False:
        metrics.route = "balance_declined"
        yield {"type": "message", "text": "Хорошо. Чем ещё помочь по услугам Мотива?"}
        return

    # Запускаем чтение одновременно с NLU. Для уточнения и посторонней темы профиль ждать не нужно.
    profile_task = asyncio.create_task(load_profile()) if profile is None else None
    kb_task = None
    secondary_intent = None
    entities = None
    try:
        if confirmation is True:
            intent = Intent.BALANCE
        elif is_apn_follow_up(body):
            intent = Intent.INTERNET_DOWN
        elif is_charge_follow_up(body):
            intent = Intent.CHARGE_DISPUTE
        elif is_operator_request(body):
            intent = Intent.OTHER_SUPPORT
        else:
            start = perf_counter()
            try:
                classification = await _classify(body, nlu, deadline, metrics.request_id)
                intent = classification.intent
                secondary_intent = (None if body.message.strip() in _SECONDARY_TOPICS.values()
                                    else classification.secondary_intent)
                entities = classification.entities
            finally:
                metrics.nlu_ms = round((perf_counter() - start) * 1000, 3)
        metrics.intent = intent.value

        # Запрос к справке не зависит от профиля: поиск идёт параллельно с ожиданием профиля, а не после него.
        query = kb_query(intent, body)
        kb_task = asyncio.create_task(search(query)) if query else None

        async def search_prefetched(text: str) -> tuple[dict, ...]:
            return await kb_task if kb_task is not None and text == query else await search(text)

        if intent not in PROFILELESS_INTENTS:
            yield {"type": "status", "label": profile_status(intent)}
            if profile_task is not None:
                try:
                    profile = await profile_task
                except httpx.HTTPStatusError as exc:
                    if referenced or intent == Intent.BALANCE or exc.response.status_code in (401, 403):
                        raise
                except (httpx.RequestError, TimeoutError, ValueError):
                    if referenced or intent == Intent.BALANCE:
                        raise
            if referenced and not matches_owner(referenced, profile):
                metrics.route = "owner_clarification" if intent == Intent.BALANCE else "owner_refusal"
                if intent == Intent.BALANCE:
                    yield {"type": "message", "text": BALANCE_QUESTION,
                           "buttons": [{"kind": "reply", "label": "Проверить мой баланс", "text": "Проверь мой баланс"}]}
                else:
                    yield {"type": "message", "text": "Я могу проверить только номер, с которым вы вошли."}
                return

        explained = False
        routed = await route_intent(
            intent, body, profile, owner_checked=bool(numbers or referenced) and profile is not None, load_apn=load_apn,
            search_kb=search_prefetched, entities=entities, captcha_url=_stand_captcha_url(),
        )

        # Модель меняет только текст одного сообщения правил. Кнопки, карточки и handoff остаются как есть.
        rewrite_at = rewritable_message(routed) if ANSWER_LLM else None
        for index, event in enumerate(routed):
            if event["type"] == "handoff" and not explained:
                yield handoff_explanation(intent)
            explained = explained or event["type"] == "message"
            if index == rewrite_at:
                event = await _rewrite(event, intent, body, profile, nlu, deadline, metrics)
            metrics.route = event["type"]
            yield event
        if secondary_intent is not None:
            label = _SECONDARY_TOPICS[secondary_intent]
            yield {"type": "message", "text": "Могу также помочь со вторым вопросом.",
                   "buttons": [{"kind": "reply", "label": label, "text": label}]}
    finally:
        # Профиль и справка, которые не понадобились (отказ, уточнение, обрыв клиента), не ждём.
        pending = [task for task in (profile_task, kb_task) if task is not None]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@app.post("/chat", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
async def chat(body: ChatRequest, request: Request, authorization: str = Depends(subscriber)):
    start = perf_counter()
    # Один идентификатор связывает строку журнала агента, запрос к NLU и ответ WebView.
    incoming = request.headers.get("X-Request-ID", "")
    request_id = incoming if REQUEST_ID.fullmatch(incoming) else uuid4().hex

    async def stream():
        metrics = ChatMetrics(request_id=request_id)
        first_status_ms = None
        answer_ms = None
        try:
            async for event in events(body, authorization, request.app.state.stand, request.app.state.nlu, metrics):
                payload = sse(event)
                elapsed_ms = round((perf_counter() - start) * 1000, 3)
                if event["type"] == "status" and first_status_ms is None:
                    first_status_ms = elapsed_ms
                if event["type"] != "status" and answer_ms is None:
                    answer_ms = elapsed_ms
                yield payload
        except httpx.HTTPStatusError as exc:
            metrics.route = "error"
            answer_ms = round((perf_counter() - start) * 1000, 3)
            status = exc.response.status_code
            text = "Войдите в приложение заново." if status in (401, 403) else "Не удалось получить данные со стенда."
            yield sse({"type": "error", "text": text})
        except (httpx.RequestError, TimeoutError, ValueError):
            metrics.route = "error"
            answer_ms = round((perf_counter() - start) * 1000, 3)
            yield sse({"type": "error", "text": "Не удалось получить данные профиля. Попробуйте ещё раз."})
        finally:
            log.info("chat first_status_ms=%s answer_ms=%s profile_ms=%s nlu_ms=%s intent=%s route=%s answer=%s "
                     "answer_reason=%s request_id=%s", first_status_ms, answer_ms, metrics.profile_ms, metrics.nlu_ms,
                     metrics.intent, metrics.route, metrics.answer, metrics.answer_reason, request_id)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                      "X-Request-ID": request_id})


PROACTIVE_TIMEOUT = 4


@app.post("/chat/proactive")
async def proactive(request: Request, authorization: str = Depends(subscriber)):
    """Плашка на главной: та же диагностика интернета, что в чате. Любая ошибка — просто без плашки."""
    start = perf_counter()
    reason = "none"
    try:
        async with asyncio.timeout(PROACTIVE_TIMEOUT):
            profile = await get_profile(request.app.state.stand, authorization)
        hint = proactive_hint(profile)
        reason = "hint" if hint else "ok"
        return hint
    except (httpx.HTTPError, TimeoutError, ValueError):
        reason = "error"
        return None
    finally:
        log.info("proactive result=%s total_ms=%d", reason, (perf_counter() - start) * 1000)


@app.get("/health")
async def health():
    return {"ok": True}
