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
