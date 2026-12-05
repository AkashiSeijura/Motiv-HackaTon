"""Выбирает операции, о которых спросил абонент."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from contracts.chat import Entities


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


_NAME_WORD = re.compile(r"[^\W_]+")
_NAME_HEAD = re.compile(
    r"\b(?:(?:за|по)\s+(?:(?:услуг\w*|подписк\w*|опци\w*|пакет\w*)\s+)?|"
    r"(?:услуг\w*|подписк\w*|опци\w*)\s+)$", re.I,
)
_NAME_TAIL = re.compile(
    r"\s*(?:$|[,.;!?\n:]|\d|(?:от|за)\s+\d|и\s+(?:почему|как|когда|сколько|что)\b|"
    r"(?:[—–]\s*)?\b(?:в|на|с|до|после|сегодня|вчера|позавчера|"
    r"если|хотя|когда|потому|ведь|котор\w*|кажд\w*|пожалуйста|сняли|списали|удержали|ушли)\b)", re.I,
)
_QUOTED = re.compile(r'[«“"]([^»”"]+)[»”"]')
_SERVICE_REFERENCE = re.compile(
    r"\b(?:за|по)\s+(?:не[её]|него|ним|ней|эту\s+услугу|этой\s+услуге|эту\s+подписку)\b", re.I,
)
_SERVICE_FILTER = re.compile(
    r"\bза\s+(?!(?:что|чего|какие?\w*|котор\w*|это\w*|так\w*|"
    r"последн\w*|прошл\w*|текущ\w*|предыдущ\w*|сутки|месяц|неделю|период|"
    r"сегодня|вчера|позавчера|день|время|вс[её]|списани\w*|операци\w*|удержани\w*)\b)[а-яёa-z]", re.I,
)
_ENDINGS = {
    "ая": ("ую", "ой", "ою"), "яя": ("юю", "ей", "ею"),
    "ый": ("ого", "ому", "ым", "ом"), "ой": ("ого", "ому", "ым", "ом"),
    "ий": ("его", "ему", "им", "ем", "ого", "ому", "ым", "ом"),
    "ое": ("ого", "ому", "ым", "ом"), "ее": ("его", "ему", "им", "ем"),
    "ые": ("ых", "ыми", "ым"), "ие": ("их", "ими", "им"),
    "а": ("у", "ы", "и", "е", "ой", "ою"), "я": ("ю", "и", "е", "ей", "ею"),
    "о": ("а", "у", "ом", "е"), "е": ("я", "ю", "ем"),
    "ь": ("и", "я", "ю", "ем", "ью"), "й": ("я", "ю", "ем", "е"),
}
_CONSONANT = re.compile(r"[бвгджзклмнпрстфхцчшщ]$")
ChargeKey = tuple[str, int | str]


@dataclass(frozen=True)
class ChargeSelection:
    profile: dict
    has_filter: bool
    positive_operations: int
    ambiguous_filters: bool = False
    dates: tuple[date, ...] = ()
    read_only: bool = False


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
    return " ".join(_NAME_WORD.findall(text.casefold().replace("ё", "е")))


def is_all_charges(message: str) -> bool:
    return re.fullmatch(r"(?:покажи(?:те)?\s+)?все\s+(?:списания|операции)", message.casefold().strip(" .!?…")) is not None


def is_charge_clarification(message: str) -> bool:
    text = message.casefold().strip(" .!?…")
    return (
        is_all_charges(text) or _RELATIVE_DATE.fullmatch(text) is not None
        or _DATE.fullmatch(text) is not None
        or _TEXT_DATE.fullmatch(text) is not None
        or _CURRENCY_AMOUNT.fullmatch(text) is not None
        or re.fullmatch(_AMOUNT, text) is not None
        or _QUOTED.fullmatch(text) is not None
        or re.fullmatch(r"за\s+(?!(?:что|сколько|как|когда|как\w+|где)\b)[^?!]{1,60}", text) is not None
    )


def _requested_days(text: str, today: date, *, include_relative: bool) -> set[date]:
    days = {_operation_date(value) for value in _DATE.findall(text)} - {None}
    for day, month, year in _TEXT_DATE.findall(text):
        try:
            days.add(date(int(year) if year else today.year, _MONTHS.index(month) + 1, int(day)))
        except ValueError:
            continue
    if include_relative:
        for relative in _RELATIVE_DATE.findall(text):
            days.add(today - timedelta(days={"сегодня": 0, "вчера": 1, "позавчера": 2}[relative]))
    return days


def _requested_amounts(text: str) -> set[Decimal]:
    amounts = _CURRENCY_AMOUNT.findall(text) or _BARE_AMOUNT.findall(text)
    if not amounts and (bare := re.fullmatch(_AMOUNT, text.strip(" .!?…"))):
        amounts = [bare[1]]
    return {_money(value) for value in amounts} - {None}



def is_service_reference(message: str) -> bool:
    return _SERVICE_REFERENCE.search(message) is not None


def _operation_names(operation: dict) -> tuple[str, ...]:
    return tuple(name for field in ("description", "name", "title")
                 if isinstance(name := operation.get(field), str) and name.strip())


def _charge_key(operation: dict) -> ChargeKey:
    code = operation.get("service_id")
    if type(code) is int and code > 0:
        return "service", code
    names = _operation_names(operation)
    return "label", names[0].strip() if names else str(operation.get("type", ""))


def _aliases(profile: dict, operations: list[dict]) -> dict[tuple[str, ...], set[ChargeKey]]:
    names: dict[tuple[str, ...], set[ChargeKey]] = {}
    for operation in operations:
        key = _charge_key(operation)
        for name in _operation_names(operation):
            if words := tuple(_normalized(name).split()):
                names.setdefault(words, set()).add(key)
    catalog = profile.get("available_services")
    if isinstance(catalog, list):
        for service in catalog:
            if not isinstance(service, dict) or type(service.get("id")) is not int:
                continue
            key = ("service", service["id"])
            if isinstance(name := service.get("name"), str):
                if words := tuple(_normalized(name).split()):
                    names.setdefault(words, set()).add(key)
    # Для названия вида «Гороскоп дня» запрос «Гороскоп каждый день» содержит его краткую форму.
    for words, keys in tuple(names.items()):
        if len(words) >= 2 and words[-1] == "дня":
            names.setdefault((words[-2],), set()).update(keys)
    return names


def _matches_word(name: str, word: str) -> bool:
    if name == word:
        return True
    if not name.isalpha() or not word.isalpha():
        return False
    # Ограниченные падежные окончания. Совпадение по произвольному префиксу не считается.
    for size in (2, 1):
        ending = name[-size:]
        stem = name[:-size]
        if ending in _ENDINGS:
            return len(stem) >= 3 and word.startswith(stem) and word[len(stem):] in _ENDINGS[ending]
    return (
        len(name) >= 3 and _CONSONANT.search(name) is not None
        and word.startswith(name) and word[len(name):] in ("а", "у", "ом", "е", "ы", "и", "ов", "ам", "ами", "ах")
    )


def _matching_services(text: str, aliases: dict[tuple[str, ...], set[ChargeKey]]) -> set[ChargeKey] | None:
    mentions = set()
    incomplete_name = False
    # В кавычках всё название должно совпасть целиком. Снаружи короткое имя внутри
    # длинного совпадения не считается отдельным упоминанием.
    for index, part in enumerate(_QUOTED.split(text)):
        tokens = tuple(_NAME_WORD.finditer(part))
        words = tuple(token[0].casefold().replace("ё", "е") for token in tokens)
        candidates = []
        for name, keys in aliases.items():
            size = len(name)
            starts = range(len(words) - size + 1) if index % 2 == 0 or size == len(words) else ()
            for start in starts:
                end = start + size
                span = words[start:end]
                if all(_matches_word(term, token) for term, token in zip(name, span)):
                    candidates.append((start, end, name == span, keys))
        for start, end, exact, keys in candidates:
            if any(left <= start and end <= right
                   and (left < start or end < right or (not exact and other_exact))
                   for left, right, other_exact, _ in candidates):
                continue
            before = part[:tokens[start].start()]
            after = part[tokens[end - 1].end():]
            if index % 2 == 0 and _NAME_HEAD.search(before) and not _NAME_TAIL.match(after):
                incomplete_name = True
                continue
            mentions.update(keys)
    if incomplete_name:
        return set()
    return mentions or None


def select_charges(
    profile: dict, message: str, today: date, *, previous_messages: tuple[str, ...] = (),
    name_context: tuple[str, ...] = (), assistant_name_hint: str = "",
    awaiting_clarification: bool = False, entities: Entities | None = None,
) -> ChargeSelection:
    detail = profile.get("detalization")
    operations = detail.get("operations") if isinstance(detail, dict) else None
    if not isinstance(operations, list):
        return ChargeSelection(profile, False, 0)

    operations = [operation for operation in operations if isinstance(operation, dict)]
    if is_all_charges(message):
        previous_messages = ()
        awaiting_clarification = False
    names = _aliases(profile, operations)
    paid_keys = {_charge_key(operation) for operation in operations
                 if (price := _money(operation.get("price"))) is not None and price > 0}
    days, amounts, service_keys = set(), set(), None
    read_only = False
    for index, turn in enumerate((message, *previous_messages)):
        text = turn.casefold()
        days = days or _requested_days(text, today, include_relative=index == 0)
        if index and not days and _RELATIVE_DATE.search(text):
            # В истории нет времени реплики, поэтому её «вчера» нельзя привязать к текущей дате.
            return ChargeSelection(profile, True, 0, ambiguous_filters=True)
        amounts = amounts or _requested_amounts(text)
        if service_keys is None:
            matches = _matching_services(turn, names)
            if matches is not None or _QUOTED.search(turn) or (_SERVICE_FILTER.search(turn) and not is_service_reference(turn)):
                service_keys = (matches or set()) & paid_keys
        if index == 0:
            if service_keys is None and is_service_reference(turn):
                # Из соседней темы переносим только ссылку на известное имя.
                for source in name_context:
                    keys = _matching_services(source, names)
                    if keys is not None:
                        service_keys = keys & paid_keys
                        break
                if service_keys is None:
                    # Старый ответ может подсказать имя, но от него нельзя переходить к действию.
                    service_keys = (_matching_services(assistant_name_hint, names) or set()) & paid_keys
                    service_keys = service_keys or None
                    read_only = service_keys is not None
            elif awaiting_clarification and service_keys is None and not days and not amounts:
                return ChargeSelection(profile, True, 0, ambiguous_filters=True)

    # Сущности — только указатели для поиска в актуальном профиле; они не становятся фактами ответа.
    # Явные критерии вопроса имеют приоритет. Если их нет, подсказка модели может
    # сузить только поиск операций; действия по такому выбору запрещены.
    if (entities is not None and not is_all_charges(message) and not is_service_reference(message)
            and not days and not amounts and service_keys is None):
        if entities.date is not None:
            days.add(entities.date)
            read_only = True
        if entities.amount is not None:
            amounts.add(entities.amount)
            read_only = True
        if entities.service is not None:
            service_keys = (_matching_services(f"«{entities.service}»", names) or set()) & paid_keys
            if not service_keys:
                return ChargeSelection(profile, True, 0, read_only=True)
            read_only = True
    if len(days) > 1 or len(amounts) > 1 or (service_keys and len(service_keys) > 1):
        return ChargeSelection(profile, True, 0, ambiguous_filters=True)
    if is_service_reference(message) and service_keys is None:
        return ChargeSelection(profile, True, 0, ambiguous_filters=True)

    # Неизвестное имя не подтверждается; сохраняем независимые фильтры даты и суммы.
    if service_keys == set():
        service_keys = None

    day = next(iter(days), None)
    amount = next(iter(amounts), None)
    has_filter = day is not None or amount is not None or service_keys is not None
    selected = []
    positive_keys = []
    selected_dates = set()
    for operation in operations:
        price = _money(operation.get("price"))
        when = _operation_date(operation.get("date") or operation.get("at"))
        key = _charge_key(operation)
        if day is not None and when != day:
            continue
        if amount is not None and price != amount:
            continue
        if service_keys is not None and key not in service_keys:
            continue
        if has_filter:
            selected.append({**operation, "price": price} if price is not None else operation)
        if price is not None and price > 0:
            positive_keys.append(key)
            if when is not None:
                selected_dates.add(when)

    if not has_filter:
        return ChargeSelection(profile, False, len(positive_keys))
    filtered = {**profile, "detalization": {**detail, "operations": selected}}
    return ChargeSelection(filtered, True, len(positive_keys), len(set(positive_keys)) > 1,
                           tuple(sorted(selected_dates)), read_only)
