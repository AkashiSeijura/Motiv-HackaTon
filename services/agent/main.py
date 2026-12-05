import os
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from contracts.chat import ChatRequest, Classification, Intent
from contracts.events import sse
from services.agent.rules import BALANCE_QUESTION, balance_card, balance_context, matches_owner, mentioned_numbers
from services.agent.stand import get_profile


bearer = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with (
        httpx.AsyncClient(base_url=os.environ["STAND_URL"], timeout=10) as stand,
        httpx.AsyncClient(base_url=os.getenv("NLU_URL", "http://nlu:8000"), timeout=15) as nlu,
    ):
        app.state.stand = stand
        app.state.nlu = nlu
        yield


app = FastAPI(title="Мотив · API чата", lifespan=lifespan)
origins = os.getenv("WEB_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["POST"], allow_headers=["Authorization", "Content-Type"])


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


async def events(body: ChatRequest, authorization: str, stand: httpx.AsyncClient, nlu: httpx.AsyncClient):
    yield {"type": "status", "label": "Разбираю вопрос…"}
    profile = None
    numbers = mentioned_numbers(body.message)
    if numbers:
        profile = await get_profile(stand, authorization)
        if not matches_owner(numbers, profile):
            yield {"type": "message", "text": "Я могу проверить только номер, с которым вы вошли."}
            return

    referenced, confirmation = balance_context(body.message, body.history)
    if confirmation is False:
        yield {"type": "message", "text": "Хорошо. Чем ещё помочь по услугам Мотива?"}
        return
    if confirmation is True:
        intent = Intent.BALANCE
    else:
        try:
            result = await nlu.post("/v1/classify", json=body.model_dump())
            result.raise_for_status()
            intent = Classification.model_validate(result.json()).intent
        except (httpx.HTTPError, ValueError):
            yield {"type": "error", "text": "Не удалось распознать вопрос. Попробуйте ещё раз."}
            return

    if intent == Intent.OFF_TOPIC:
        yield {"type": "message", "text": "Я помогаю с услугами Мотива. Что проверить по вашему номеру?"}
    elif intent == Intent.UNCLEAR:
        yield {"type": "message", "text": "Что хотите проверить: баланс, интернет или списание?",
               "buttons": [{"kind": "reply", "label": "Баланс", "text": "Проверь баланс"}]}
    elif intent == Intent.BALANCE:
        yield {"type": "status", "label": "Проверяю баланс…"}
        if profile is None:
            profile = await get_profile(stand, authorization)
            if referenced and not matches_owner(referenced, profile):
                yield {"type": "message", "text": BALANCE_QUESTION,
                       "buttons": [{"kind": "reply", "label": "Проверить мой баланс", "text": "Проверь мой баланс"}]}
                return
        card = balance_card(profile)
        if card is not None:
            yield card
        else:
            yield {"type": "message", "text": "Стенд не вернул полный баланс. Передать вопрос оператору?",
                   "buttons": [{"kind": "handoff", "label": "Позвать оператора", "question": body.message,
                                "summary": "В профиле недостаточно данных для расчёта баланса.",
                                "checked": ["профиль"], "intent": intent}]}
    else:
        yield {"type": "handoff", "question": body.message, "intent": intent,
               "summary": "Для решения вопроса по услугам Мотива нужна помощь оператора.",
               "checked": ["владелец номера"] if profile is not None else []}


@app.post("/chat", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
async def chat(body: ChatRequest, request: Request, authorization: str = Depends(subscriber)):
    async def stream():
        try:
            async for event in events(body, authorization, request.app.state.stand, request.app.state.nlu):
                yield sse(event)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            text = "Войдите в приложение заново." if status in (401, 403) else "Не удалось получить данные со стенда."
            yield sse({"type": "error", "text": text})
        except (httpx.RequestError, ValueError):
            yield sse({"type": "error", "text": "Не удалось получить данные профиля. Попробуйте ещё раз."})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/chat/proactive")
async def proactive(authorization: str = Depends(subscriber)):
    return None


@app.get("/health")
async def health():
    return {"ok": True}
