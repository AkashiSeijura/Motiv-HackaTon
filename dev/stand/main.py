"""Локальный стенд с вымышленными абонентами."""
import json
import secrets
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials, HTTPBearer


app = FastAPI(title="Учебный стенд · только локальная разработка")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])
profiles = json.loads(Path(__file__).with_name("profiles.json").read_text(encoding="utf-8"))
access_tokens: dict[str, str] = {}
refresh_tokens: dict[str, str] = {}


@app.exception_handler(HTTPException)
async def stand_error(request: Request, exc: HTTPException):
    body = exc.detail if isinstance(exc.detail, dict) else {"code": 10111, "message": str(exc.detail)}
    return JSONResponse(body, status_code=exc.status_code)


@app.post("/oauth/token")
async def login(request: Request, credentials: HTTPBasicCredentials = Depends(HTTPBasic())):
    if (credentials.username, credentials.password) != ("demo", "demo"):
        return JSONResponse({"code": 10111, "message": "Неверный доступ команды"}, status_code=401)
    fields = parse_qs((await request.body()).decode())
    if fields.get("grant_type") == ["refresh_token"]:
        number = refresh_tokens.pop(fields.get("refresh_token", [""])[0], None)
    elif fields.get("grant_type") == ["password"] and fields.get("password") == ["motiv2026"]:
        number = fields.get("username", [""])[0]
    else:
        number = None
    if number not in profiles:
        return JSONResponse({"code": 10110, "message": "Проверьте номер или данные для входа"}, status_code=400)
    access, refresh = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    access_tokens[access] = refresh_tokens[refresh] = number
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer"}


def subscriber(credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
    number = access_tokens.get(credentials.credentials) if credentials else None
    if not number:
        raise HTTPException(401, {"code": 10121, "message": "Войдите в учебный стенд"})
    return number


@app.get("/profile")
async def profile(number: str = Depends(subscriber)):
    return profiles[number]


@app.post("/handoff")
async def handoff(payload: dict, number: str = Depends(subscriber)):
    return {"ticket_id": "LOCAL-" + uuid4().hex[:8], "message": "Обращение принято учебным стендом."}


@app.get("/kb/search")
async def search_kb(q: str, limit: int = Query(5, ge=0), number: str = Depends(subscriber)):
    terms = q.casefold().split()
    if limit and any(term in {"apn", "точка", "доступа"} for term in terms):
        return {"results": [{"article_id": "local-apn", "title": "Настройка интернета",
                             "section": "Мобильный интернет", "text": "Точка доступа (APN): inet.ycc.ru",
                             "score": 1.0, "url": ""}]}
    return {"results": []}


@app.get("/health")
async def health():
    return {"ok": True}
