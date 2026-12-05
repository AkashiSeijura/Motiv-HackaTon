"""Выбирает операции, о которых спросил абонент."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation


_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\b")
_RELATIVE_DATE = re.compile(r"\b(?:сегодня|позавчера|вчера)\b")
_AMOUNT = r"(\d+(?:[ \u00a0\u202f]\d{3})*(?:[,.]\d{1,2})?)"
_CURRENCY_AMOUNT = re.compile(r"(?<![\d.,])" + _AMOUNT + r"\s*(?:₽|руб(?:\.|\w*\b))")
_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
    "сентября", "октября", "ноября", "декабря",
)
_TEXT_DATE = re.compile(r"\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r")(?:\s+(\d{4}))?\b")
_BARE_AMOUNT = re.compile(
    r"\b(?:списали|сняли)\s+" + _AMOUNT + r"(?![\d.,–-]|\s+(?:" + "|".join(_MONTHS) + r")\b)"
)


@dataclass(frozen=True)
class ChargeSelection:
    profile: dict
    has_filter: bool
    positive_operations: int
    ambiguous_filters: bool = False


def _money(value: object) -> Decimal | None:
    try:
        amount = Decimal(str(value).replace(",", ".").translate(str.maketrans("", "", " \u00a0\u202f")))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def _operation_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        try:
            return datetime.strptime(value, "%d.%m.%Y").date()
        except ValueError:
            return None


def _normalized(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def is_charge_clarification(message: str) -> bool:
    text = message.casefold().strip(" .!?…")
    return (
        _RELATIVE_DATE.fullmatch(text) is not None
        or _DATE.fullmatch(text) is not None
        or _TEXT_DATE.fullmatch(text) is not None
        or _CURRENCY_AMOUNT.fullmatch(text) is not None
        or re.fullmatch(_AMOUNT, text) is not None
        or re.fullmatch(r"за\s+[^?!]{1,60}", text) is not None
    )


def _requested_days(text: str, today: date) -> set[date]:
    days = {_operation_date(value) for value in _DATE.findall(text)} - {None}
    for day, month, year in _TEXT_DATE.findall(text):
        try:
            days.add(date(int(year) if year else today.year, _MONTHS.index(month) + 1, int(day)))
        except ValueError:
            continue
    for relative in _RELATIVE_DATE.findall(text):
        days.add(today - timedelta(days={"сегодня": 0, "вчера": 1, "позавчера": 2}[relative]))
    return days


def _requested_amounts(text: str) -> set[Decimal]:
    amounts = _CURRENCY_AMOUNT.findall(text) or _BARE_AMOUNT.findall(text)
    if not amounts and (bare := re.fullmatch(_AMOUNT, text.strip(" .!?…"))):
        amounts = [bare[1]]
    return {_money(value) for value in amounts} - {None}


def select_charges(profile: dict, message: str, today: date, *, previous_message: str = "") -> ChargeSelection:
    detail = profile.get("detalization")
    operations = detail.get("operations") if isinstance(detail, dict) else None
    if not isinstance(operations, list):
        return ChargeSelection(profile, False, 0)

    text = message.casefold()
    previous = previous_message.casefold()
    days = _requested_days(text, today) or _requested_days(previous, today)
    amounts = _requested_amounts(text) or _requested_amounts(previous)
    if len(days) > 1 or len(amounts) > 1:
        return ChargeSelection(profile, True, 0, ambiguous_filters=True)

    normalized_text = f" {_normalized(message)} "
    normalized_previous = f" {_normalized(previous_message)} "
    catalog = profile.get("available_services")
    service_ids = set()
    previous_service_ids = set()
    if isinstance(catalog, list):
        for service in catalog:
            if not isinstance(service, dict) or type(service.get("id")) is not int:
                continue
            name = service.get("name")
            if not isinstance(name, str) or not (name := _normalized(name)):
                continue
            if f" {name} " in normalized_text:
                service_ids.add(service["id"])
            if f" {name} " in normalized_previous:
                previous_service_ids.add(service["id"])
    service_ids = service_ids or previous_service_ids

    day = next(iter(days), None)
    amount = next(iter(amounts), None)
    has_filter = day is not None or amount is not None or bool(service_ids)
    selected = []
    positive = 0
    for operation in operations:
        if not isinstance(operation, dict):
            continue
        price = _money(operation.get("price"))
        if has_filter:
            when = _operation_date(operation.get("date") or operation.get("at"))
            if day is not None and when != day:
                continue
            if amount is not None and price != amount:
                continue
            code = operation.get("service_id")
            if service_ids and (type(code) is not int or code not in service_ids):
                continue
            selected.append({**operation, "price": price} if price is not None else operation)
        if price is not None and price > 0:
            positive += 1

    if not has_filter:
        return ChargeSelection(profile, False, positive)
    filtered = {**profile, "detalization": {**detail, "operations": selected}}
    return ChargeSelection(filtered, True, positive)
