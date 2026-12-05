"""Доступ агента к данным абонента. Профиль выбирает стенд по Bearer-токену."""
import logging
from decimal import Decimal
from time import perf_counter

import httpx


async def get_profile(client: httpx.AsyncClient, authorization: str) -> dict:
    start = perf_counter()
    status = None
    try:
        response = await client.get("/profile", headers={"Authorization": authorization})
        status = response.status_code
        response.raise_for_status()
    finally:
        logging.getLogger("uvicorn.error").info("stand=profile http_status=%s duration_ms=%d",
                                               status, (perf_counter() - start) * 1000)
    profile = response.json(parse_float=Decimal)
    if not isinstance(profile, dict):
        raise ValueError("Некорректный профиль")
    return profile


async def search_kb(client: httpx.AsyncClient, authorization: str, query: str) -> tuple[dict, ...]:
    start = perf_counter()
    status = None
    try:
        response = await client.get(
            "/kb/search", params={"q": query, "limit": 5}, headers={"Authorization": authorization}
        )
        status = response.status_code
        response.raise_for_status()
        results = response.json()
    finally:
        logging.getLogger("uvicorn.error").info("stand=kb_search http_status=%s duration_ms=%d",
                                               status, (perf_counter() - start) * 1000)
    if isinstance(results, dict):
        results = results.get("results")
    if not isinstance(results, list):
        raise ValueError("Некорректный ответ базы знаний")
    return tuple(result for result in results if isinstance(result, dict))
