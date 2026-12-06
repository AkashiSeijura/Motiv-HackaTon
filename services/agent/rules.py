"""Правила получают данные профиля и формируют события для WebView."""
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from contracts.chat import Turn


PHONE = re.compile(r"(?<!\d)\+?\d(?:[ ()\u00a0-]*\d){9,14}(?!\d)")
BALANCE_QUESTION = "Проверить баланс номера, с которым вы вошли?"
OWN_ACCOUNT = re.compile(
    r"(?<!не )\b(?:(?:мой|свой|моего|своего|моему|своему|мо[её]м|сво[её]м) "
    r"(?:баланс|сч[её]т|номер)\w*|у меня (?:баланс|денег|на сч[её]те)|баланс у меня)\b"
)
OTHER_ACCOUNT = re.compile(r"\b(?:его|е[её]|их|чуж\w*)\b")

COOLDOWN_SERVICES = {2207, 2208}
MOBILE_INTERNET = 1244
ACCESSIBLE_INTERNET = 2027
TARIFF_RESTART = 1249
EXTRA_INTERNET = 1740
INTERNET_SERVICE_ACTIONS = {
    (MOBILE_INTERNET, "activate"): "Подключить мобильный интернет",
    (ACCESSIBLE_INTERNET, "deactivate"): "Отключить «Доступный интернет»",
    (TARIFF_RESTART, "activate"): "Перезагрузить тариф",
    (EXTRA_INTERNET, "activate"): "Подключить пакет интернета",
}
ALLOWED_RESOURCES_URL = "https://whitelist.motivtelecom.ru/"
KOPECK = Decimal("0.01")
MIN_ONLINE_PAYMENT = Decimal("1.00")
APN_QUERY = "настройка мобильного интернета точка доступа APN"
APN_SETTING = re.compile(
    r"\bAPN\b\)?(?:\s*[:=—–-]\s*|\s+(?:(?:укажите|введите)\s+)?)"
    r"[\"«`]?(?P<value>(?:[a-z0-9-]+\.)+[a-z0-9-]+)\b",
    re.IGNORECASE,
)
CHARGE_REVIEW = re.compile(
    r"\b(?:верни(?:те)?|вернуть|возврат\w*|оспор\w*|возмест\w*|компенсац\w*|"
    r"не\s+соглас(?:ен|на|ны))\b",
    re.IGNORECASE,
)
CHARGE_LABELS = {"fee": "Абонплата", "call": "Звонок", "sms": "SMS"}
PACKAGE_UNITS = {
    "гб": ("Интернет", "ГБ"),
    "gb": ("Интернет", "ГБ"),
    "мин": ("Минуты", "мин"),
    "min": ("Минуты", "мин"),
    "sms": ("SMS", "SMS"),
    "смс": ("SMS", "SMS"),
}
SERVICE_ALIASES = {
    MOBILE_INTERNET: ("мобильный интернет",),
    ACCESSIBLE_INTERNET: ("доступный интернет",),
    TARIFF_RESTART: ("перезагрузка тарифа", "перезагрузить тариф"),
    EXTRA_INTERNET: ("3 гб", "3 gb", "3 гигабайта"),
}
SERVICE_REQUEST_PREFIX = re.compile(
    r"^(?:(?:подключи(?:те|ть)?|отключи(?:те|ть)?|активируй(?:те)?|деактивируй(?:те)?|"
    r"прошу|хочу|можно|пожалуйста|мне)\s+)+"
)
BULK_SERVICE_REQUEST = re.compile(
    r"\b(?:все|всех|любые|каждую)\b(?:\s+(?:мои|подключенные|платные|активные))*"
    r"(?:\s+(?:услуг\w*|подписк\w*|опци\w*|включая\b)|$)"
)
NEGATED_SERVICE_REQUEST = re.compile(r"\bне\s+(?:подключ\w*|отключ\w*|активиру\w*|деактивиру\w*)\b")


@dataclass(frozen=True)
class InternetDiagnosis:
    reason_id: int | None
    checked: tuple[str, ...]
    event: dict
    top_up_min_rub: Decimal | None = None


def mentioned_numbers(text: str) -> set[str]:
    numbers = set()
    for match in PHONE.findall(text):
        digits = re.sub(r"\D", "", match)
        if len(digits) == 11 and digits[0] in "78":
            digits = digits[1:]
        numbers.add(digits)
    return numbers


def matches_owner(numbers: set[str], profile: dict) -> bool:
    owner = profile.get("owner")
    return isinstance(owner, dict) and len(numbers) == 1 and numbers == mentioned_numbers(str(owner.get("msisdn", "")))


def _account_in_turn(text: str, previous: set[str], asked: bool) -> tuple[set[str], bool | None]:
    text = " ".join(text.casefold().split()).strip(" .,!?:…")
    if asked and text in {"да", "да, проверь", "проверь", "мой", "свой", "давай", "да, мой"}:
        return set(), True
    if asked and text in {"нет", "не надо", "нет, спасибо"}:
        return previous, False
    numbers = mentioned_numbers(text)
    if numbers or (OWN_ACCOUNT.search(text) and not OTHER_ACCOUNT.search(text)):
        return numbers, None
    return previous, None


def balance_context(message: str, history: list["Turn"]) -> tuple[set[str], bool | None]:
    """Последний выбор абонента и ответ на адресный вопрос о своём балансе."""
    numbers: set[str] = set()
    asked = False
    for turn in history:
        if turn.role == "user":
            numbers, _ = _account_in_turn(turn.content, numbers, asked)
        asked = turn.role == "assistant" and turn.content == BALANCE_QUESTION
    return _account_in_turn(message, numbers, asked)


def _balance_amount(profile: dict) -> Decimal | None:
    try:
        balances = profile["billing"]["balance"]
        if not isinstance(balances, list) or not balances:
            return None
        total = sum(Decimal(str(row["sum"])) for row in balances)
    except (KeyError, TypeError, InvalidOperation):
        return None
    return total if total.is_finite() else None


def _rubles(amount: Decimal) -> str:
    return format(amount, ".2f").replace(".", ",") + " ₽"


def balance_card(profile: dict) -> dict | None:
    total = _balance_amount(profile)
    if total is None:
        return None
    return {"type": "card", "title": "Ваш счёт", "rows": [{"label": "Баланс", "value": _rubles(total)}]}


def negative_balance_topup(profile: dict) -> Decimal | None:
    balance = _balance_amount(profile)
    if balance is None or balance >= 0:
        return None
    return (-balance + Decimal("10")).quantize(KOPECK, rounding=ROUND_CEILING)


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _nonnegative_decimal(value: object) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _active_services(billing: dict) -> set[int] | None:
    services = billing.get("services")
    if not isinstance(services, dict):
        return None
    regular = services.get("service", [])
    tariff = services.get("ownTariffService", billing.get("ownTariffService", []))
    if not isinstance(regular, list) or not isinstance(tariff, list):
        return None
    ids = set()
    for service in regular + tariff:
        if not isinstance(service, dict) or type(service.get("id")) is not int:
            return None
        if not service.get("is_blocked", False):
            ids.add(service["id"])
    return ids


def _remaining_gb(billing: dict) -> Decimal | None:
    packages = billing.get("resourcePack")
    if not isinstance(packages, list):
        return None
    total = None
    for package in packages:
        unit = _object(package).get("unit_name")
        if not isinstance(unit, str):
            return None
        if unit.strip().casefold() not in {"гб", "gb"}:
            continue
        volume = _nonnegative_decimal(package.get("volume"))
        if volume is None:
            return None
        total = volume if total is None else total + volume
    return total


def _next_charge_date(billing: dict, roaming: dict) -> str | None:
    tariff = _object(_object(billing.get("tariff")).get("tariffPlan"))
    for value, date_format in (
        (roaming.get("charge_date"), "%Y-%m-%d"),
        (tariff.get("nextChargeDate"), "%d.%m.%Y"),
    ):
        if isinstance(value, str):
            try:
                return datetime.strptime(value, date_format).strftime("%d.%m.%Y")
            except ValueError:
                continue
    return None


def _available_service(profile: dict, service_id: int, action: str) -> dict | None:
    catalog = profile.get("available_services")
    if not isinstance(catalog, list):
        return None
    for service in catalog:
        entry = _object(service)
        if type(entry.get("id")) is not int or entry["id"] != service_id:
            continue
        if entry.get("can_" + action) is not True:
            return None
        if action == "deactivate" and entry.get("is_active") is not True:
            return None
        if action == "activate" and entry.get("is_active") is True:
            return None
        return entry
    return None


def _monthly_fee(roaming: dict) -> Decimal | None:
    constructor = _object(_object(roaming.get("tariff")).get("constructor"))
    return _nonnegative_decimal(constructor.get("abon"))


def tariff_card(profile: dict) -> dict | None:
    billing = _object(profile.get("billing"))
    plan = _object(_object(billing.get("tariff")).get("tariffPlan"))
    name = plan.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    rows = [{"label": "Тариф", "value": name.strip()}]
    fee = _monthly_fee(_object(profile.get("roaming")))
    if fee is not None:
        rows.append({"label": "Абонплата", "value": _rubles(fee)})
    return {"type": "card", "title": "Ваш тариф", "rows": rows}


def _quantity(amount: Decimal) -> str:
    value = format(amount, "f")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return value.replace(".", ",")


def quota_card(profile: dict) -> dict | None:
    packs = _object(profile.get("billing")).get("resourcePack")
    if not isinstance(packs, list):
        return None
    rows = []
    for package in packs:
        entry = _object(package)
        unit = entry.get("unit_name")
        kind = PACKAGE_UNITS.get(unit.strip().casefold()) if isinstance(unit, str) else None
        volume = _nonnegative_decimal(entry.get("volume"))
        if kind is None or volume is None:
            continue
        label, unit_label = kind
        name = entry.get("name")
        if isinstance(name, str) and name.strip():
            label = name.strip()
        nominal = _nonnegative_decimal(entry.get("nominal"))
        quantity = _quantity(volume)
        if nominal is not None and nominal >= volume:
            quantity += f" из {_quantity(nominal)}"
        rows.append({"label": label, "value": f"{quantity} {unit_label}"})
    if not rows:
        return None
    return {"type": "card", "title": "Остатки пакетов", "rows": rows}


def charge_date_card(profile: dict) -> dict | None:
    date = _next_charge_date(_object(profile.get("billing")), _object(profile.get("roaming")))
    if date is None:
        return None
    return {"type": "card", "title": "Следующее списание", "rows": [{"label": "Дата списания", "value": date}]}


def _activation_price(profile: dict, entry: dict) -> Decimal | None:
    price = _nonnegative_decimal(entry.get("price_rub"))
    if entry["id"] == TARIFF_RESTART and price != _monthly_fee(_object(profile.get("roaming"))):
        return None
    return price


def _internet_service_button(profile: dict, service_id: int, action: str) -> dict | None:
    label = INTERNET_SERVICE_ACTIONS.get((service_id, action))
    entry = _available_service(profile, service_id, action)
    if label is None or entry is None:
        return None
    if action == "activate":
        price = _activation_price(profile, entry)
        if price is None:
            return None
        name = entry.get("name")
        if service_id == EXTRA_INTERNET and isinstance(name, str) and name.strip():
            label = f"Подключить «{name.strip()}»"
        if price > 0:
            label += f" за {_rubles(price)}"
    return {"kind": "service", "label": label, "service_id": service_id, "action": action}


def _handoff_button(intent: str, question: str | None, checked: list[str], summary: str) -> dict:
    return {
        "kind": "handoff",
        "label": "Позвать оператора",
        "summary": summary,
        "question": question,
        "checked": list(checked),
        "intent": intent,
    }


def _service_words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


_GENERIC_SERVICE_STEMS = {"услуг", "опци", "тариф", "номер", "пожал"}


def _stems(text: str) -> set[str]:
    return {word[:5] for word in text.split() if len(word) >= 4 and not word.isdigit()} - _GENERIC_SERVICE_STEMS


def _action_services(profile: dict, catalog: list, action: str) -> list[dict]:
    services = []
    for service in catalog:
        entry = _object(service)
        code = entry.get("id")
        if (type(code) is int and code not in COOLDOWN_SERVICES and isinstance(entry.get("name"), str)
                and entry["name"].strip() and _available_service(profile, code, action) is entry):
            services.append(entry)
    return services


def _services_by_stems(profile: dict, catalog: list, action: str, hint: str) -> list[dict]:
    wanted = _stems(hint)
    if not wanted:
        return []
    return [entry for entry in _action_services(profile, catalog, action) if wanted & _stems(_service_words(entry["name"]))]


def _pick_service(profile: dict, catalog: list, action: str, candidates: list[dict]) -> dict:
    """Уточнение с вариантами: кнопка отправляет полное название, следующее сообщение находит одну услугу."""
    verb = "Подключить" if action == "activate" else "Отключить"
    # Базовые услуги (интернет, роуминг) в конце: в списке «что отключить» абонент обычно ищет подписку.
    options = candidates or sorted(_action_services(profile, catalog, action),
                                   key=lambda entry: entry["id"] in {MOBILE_INTERNET, 5})
    if not options:
        return {"type": "message", "text": "Укажите действие и точное название одной услуги."}
    question = "Какую услугу подключить?" if action == "activate" else "Какую услугу отключить?"
    return {
        "type": "message",
        "text": question,
        "buttons": [
            {"kind": "reply", "label": entry["name"].strip()[:60], "text": f"{verb} {entry['name'].strip()}"}
            for entry in options[:4]
        ],
    }


def service_offer(profile: dict, action: str, service_hint: str | None) -> list[dict]:
    """Подбирает одну услугу из каталога и предлагает подтверждение в WebView."""
    catalog = profile.get("available_services")
    checked = ["доступные услуги"] if isinstance(catalog, list) else []
    intent = "deactivate_service" if action == "deactivate" else "activate_service"

    def unavailable(text: str) -> list[dict]:
        button = _handoff_button(intent, service_hint, checked, text)
        return [{"type": "message", "text": text, "buttons": [button]}]

    if action not in {"activate", "deactivate"}:
        return unavailable("Это действие с услугами можно обсудить с оператором.")
    if not isinstance(catalog, list) or not catalog:
        return unavailable("В профиле нет доступных для самостоятельного управления услуг.")

    text = _service_words(service_hint or "")
    if BULK_SERVICE_REQUEST.search(text):
        return unavailable("Массовое изменение услуг нужно согласовать с оператором.")
    if NEGATED_SERVICE_REQUEST.search(text):
        return [{"type": "message", "text": "Уточните, что вы хотите сделать с услугой."}]

    hint = SERVICE_REQUEST_PREFIX.sub("", text).removesuffix(" пожалуйста")
    exact = []
    mentioned = []
    for service in catalog:
        entry = _object(service)
        code = entry.get("id")
        name = entry.get("name")
        if type(code) is not int or code <= 0 or not isinstance(name, str) or not name.strip():
            continue
        names = (_service_words(name), *SERVICE_ALIASES.get(code, ()))
        if hint and hint in names:
            exact.append(entry)
        elif any(value and f" {value} " in f" {hint} " for value in names):
            mentioned.append(entry)
    matches = exact or mentioned
    if not matches:
        # Абонент часто называет услугу одним словом («отключите гороскоп»). Ищем по основам слов
        # только среди услуг, с которыми это действие доступно; выбор всё равно подтверждается кнопкой и SMS.
        matches = _services_by_stems(profile, catalog, action, hint)
    if len(matches) != 1:
        return [_pick_service(profile, catalog, action, matches)]

    selected, = matches
    code = selected["id"]
    if code not in COOLDOWN_SERVICES:
        is_active = selected.get("is_active")
        if action == "activate" and is_active is True:
            return [{"type": "message", "text": f"Услуга «{selected['name'].strip()}» уже подключена."}]
        if action == "deactivate" and is_active is False:
            return unavailable(f"Услуга «{selected['name'].strip()}» уже отключена.")
    entry = _available_service(profile, code, action)
    if code in COOLDOWN_SERVICES or entry is not selected:
        return unavailable("С этой услугой запрошенное действие недоступно для самостоятельного выполнения.")

    verb = "Подключить" if action == "activate" else "Отключить"
    label = f"{verb} «{selected['name'].strip()}»"
    if action == "activate":
        price = _activation_price(profile, entry)
        if price is None:
            return unavailable("В профиле нет подтверждённой стоимости подключения этой услуги.")
        if price > 0:
            label += f" за {_rubles(price)}"
    return [{
        "type": "message",
        "text": "Откройте условия услуги. Для изменения понадобится код из SMS.",
        "buttons": [{"kind": "service", "label": label, "service_id": code, "action": action}],
    }]


def _apn_from_articles(articles: tuple[dict, ...]) -> str | None:
    values = set()
    for article in articles:
        text = _object(article).get("text")
        if isinstance(text, str):
            values.update(match.group("value").casefold() for match in APN_SETTING.finditer(text))
    return next(iter(values)) if len(values) == 1 else None


def payment_status(profile: dict) -> list[dict]:
    """Показывает последние записи о платежах из профиля абонента."""
    payments = _object(profile.get("billing")).get("payment")
    statuses = {
        "paid": "оплачен",
        "success": "проведён",
        "completed": "проведён",
        "pending": "в обработке",
        "failed": "не прошёл",
        "expired": "истёк",
    }

    def payment_time(value: object) -> datetime | None:
        if not isinstance(value, str):
            return None
        # Стенд отдаёт дату платежа в виде «(17.11.26)».
        value = value.strip().strip("()").strip()
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            for date_format in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%d.%m.%y"):
                try:
                    return datetime.strptime(value, date_format)
                except ValueError:
                    continue
        return None

    rows = []
    checked = []
    if isinstance(payments, list):
        checked.append("история платежей")
        for payment in payments:
            entry = _object(payment)
            amount = _nonnegative_decimal(entry.get("sum", entry.get("amount_rub", entry.get("amount"))))
            if amount is None:
                continue
            when = payment_time(entry.get("date") or entry.get("at") or entry.get("paymentDate"))
            status = entry.get("status")
            value = _rubles(amount)
            if isinstance(status, str) and status.strip():
                raw_status = status.strip()
                value += f" · {statuses.get(raw_status.casefold(), raw_status)}"
            row = {"label": when.strftime("%d.%m.%Y") if when else "Платёж", "value": value}
            rows.append((when.replace(tzinfo=None) if when else datetime.min, row))

    if not rows:
        if isinstance(payments, list) and not payments:
            text = "В доступной истории платежей записей нет. Передаю вопрос оператору."
        else:
            text = "Стенд не вернул данные, по которым можно подтвердить платёж. Передаю вопрос оператору."
        return [
            {"type": "message", "text": text},
            {"type": "handoff", "summary": text, "checked": checked},
        ]

    rows.sort(key=lambda item: item[0], reverse=True)
    return [{
        "type": "card",
        "title": "Последние платежи",
        "rows": [row for _, row in rows[:5]],
        "buttons": [_handoff_button(
            "payment_missing", None, checked,
            "Абонент сообщает, что не может найти нужный платёж или проверить его зачисление.",
        )],
    }]


def explain_charges(profile: dict, question: str) -> dict:
    """Объясняет подтверждённые операции и предлагает отключение платных услуг."""
    operations = _object(profile.get("detalization")).get("operations")
    rows = []
    groups: dict[tuple, dict] = {}
    charged_services: dict[int, str] = {}
    checked = []
    incomplete = False
    if isinstance(operations, list):
        checked.append("операции в детализации")
        for operation in operations:
            entry = _object(operation)
            price = _nonnegative_decimal(entry.get("price"))
            if price is None:
                incomplete = True
                continue
            if price == 0:
                continue
            service_id = entry.get("service_id")
            service = type(service_id) is int and service_id > 0
            description = entry.get("description") or entry.get("name") or entry.get("title")
            if not isinstance(description, str) or not description.strip():
                operation_type = entry.get("type")
                description = "Платная услуга" if service else "Списание"
                if isinstance(operation_type, str) and not service:
                    description = CHARGE_LABELS.get(operation_type, description)
            label = description.strip()
            key = ("service", service_id) if service else ("label", label)
            group = groups.setdefault(key, {"label": label, "prices": []})
            group["prices"].append(price)
            if service and service_id not in COOLDOWN_SERVICES:
                charged_services.setdefault(service_id, label)

    # Одинаковые списания сворачиваются в одну строку: «7 × 15,00 ₽ = 105,00 ₽». Самые крупные суммы сверху.
    ordered = sorted(groups.items(), key=lambda item: sum(item[1]["prices"]), reverse=True)
    for _, group in ordered:
        prices = group["prices"]
        total = sum(prices, Decimal("0"))
        if len(prices) == 1:
            value = _rubles(total)
        elif len(set(prices)) == 1:
            value = f"{len(prices)} × {_rubles(prices[0])} = {_rubles(total)}"
        else:
            value = f"{len(prices)} списаний = {_rubles(total)}"
        rows.append({"label": group["label"], "value": value})
    if len(ordered) > 1:
        rows.append({"label": "Итого", "value": _rubles(sum((sum(g["prices"]) for _, g in ordered), Decimal("0")))})

    checked_rows = "; ".join(f"{row['label']} — {row['value']}" for row in rows[:3])
    if CHARGE_REVIEW.search(question):
        summary = "Абонент просит оспорить списание или вернуть деньги."
        if checked_rows:
            summary += f" В детализации найдены списания: {checked_rows}."
        elif checked and not incomplete:
            summary += " По доступной детализации списания не найдены."
        return {
            "type": "handoff", "question": question, "checked": checked,
            "intent": "charge_dispute", "summary": summary,
        }

    if not rows:
        text = "В доступной детализации не нашёл списаний."
        if not isinstance(operations, list) or incomplete:
            text = "В профиле недостаточно данных, чтобы объяснить списание."
        return {
            "type": "message",
            "text": text,
            "buttons": [_handoff_button("charge_dispute", question, checked, text)],
        }

    buttons = []
    service_totals = {key[1]: sum(group["prices"]) for key, group in groups.items() if key[0] == "service"}
    for service_id, description in sorted(charged_services.items(), key=lambda item: -service_totals.get(item[0], 0)):
        if len(buttons) == 3:
            break
        entry = _available_service(profile, service_id, "deactivate")
        if entry is not None:
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                name = description
            buttons.append({
                "kind": "service", "label": f"Отключить «{name.strip()}»",
                "service_id": service_id, "action": "deactivate",
            })
    summary = f"Абонент спрашивает о списаниях. В детализации найдены списания: {checked_rows}."
    title = "Списания из детализации"
    if incomplete:
        title = "Списания, которые удалось проверить"
        summary += " Часть операций без подтверждённой стоимости."
    buttons.append(_handoff_button("charge_dispute", question, checked, summary))
    return {"type": "card", "title": title, "rows": rows, "buttons": buttons}


def diagnose_internet(
    profile: dict, question: str | None = None, *, captcha_url: str | None = None,
    apn_articles: tuple[dict, ...] = (),
) -> InternetDiagnosis:
    """Проверяет профиль из GET /profile и возвращает событие для WebView.

    URL капчи, если он выдан организаторами, передаётся из конфигурации сервера.
    """
    billing = _object(profile.get("billing"))
    roaming = profile.get("roaming", {})
    restriction = profile.get("regional_restriction")
    services = _active_services(billing)
    remaining = _remaining_gb(billing)
    status = _object(roaming).get("status_id", 0) if isinstance(roaming, dict) else None
    balance = _balance_amount(profile)
    no_traffic = None if remaining is None else remaining == 0
    fee_unpaid = None if type(status) is not int else status == 3
    checked: list[str] = []

    def message(text: str, *buttons: dict, minimum: Decimal | None = None) -> InternetDiagnosis:
        event = {"type": "message", "text": text, "buttons": list(buttons)}
        return InternetDiagnosis(reason_id, tuple(checked), event, minimum)

    def handoff(summary: str) -> dict:
        return _handoff_button("internet_down", question, checked, summary)

    def missing_data(detail: str) -> InternetDiagnosis:
        return message(
            "По данным профиля не могу завершить проверку. Могу передать вопрос оператору.",
            handoff(f"Для диагностики интернета не хватило данных профиля. {detail}"),
        )

    def topup(text: str, minimum: Decimal) -> InternetDiagnosis:
        payment = max(MIN_ONLINE_PAYMENT, minimum)
        if payment > minimum:
            text = f"{text} Через форму оплаты можно внести от {_rubles(payment)}."
        button = {"kind": "topup", "label": f"Пополнить на {_rubles(payment)}", "amount": payment}
        return message(text, button, minimum=minimum)

    checks = (
        (1, "региональные ограничения", restriction if isinstance(restriction, bool) else None),
        (2, "период охлаждения SIM", None if services is None else bool(COOLDOWN_SERVICES & services)),
        (3, "остаток пакета и статус списания абонплаты", no_traffic and fee_unpaid),
        (4, "остаток пакета интернета", no_traffic),
        (5, "баланс", None if balance is None else balance < 0),
        (6, "услуга «Мобильный интернет»", None if services is None else MOBILE_INTERNET not in services),
        (7, "услуга «Доступный интернет»", None if services is None else ACCESSIBLE_INTERNET in services),
    )
    reason_id = None
    for candidate, check, triggered in checks:
        if triggered is None:
            return missing_data(f"Не удалось завершить проверку «{check}».")
        checked.append(check)
        if triggered:
            reason_id = candidate
            break
    else:
        reason_id = 8

    if reason_id == 1:
        return message(
            "В вашем регионе действуют ограничения мобильного интернета. "
            "Сейчас доступны сервисы из белого списка. Срок снятия ограничений неизвестен.",
            {"kind": "link", "label": "Доступные сервисы", "url": ALLOWED_RESOURCES_URL},
            handoff("В профиле действует региональное ограничение мобильного интернета."),
        )
    if reason_id == 2:
        text = "На вашей SIM действует период охлаждения. Для восстановления интернета пройдите проверку."
        if captcha_url:
            return message(text, {"kind": "link", "label": "Пройти проверку", "url": captcha_url})
        # По базе знаний стенда ограничение снимается проверкой с капчей или исходящим звонком на любой номер.
        return message(
            "На вашей SIM действует период охлаждения: по требованиям безопасности мобильный интернет ограничен. "
            "Чтобы снять ограничение, пройдите проверку по ссылке с капчей или сделайте исходящий звонок "
            "на любой номер. Если не поможет, позовите оператора.",
            handoff("На SIM действует период охлаждения. Абоненту предложено пройти проверку "
                    "или сделать исходящий звонок."),
        )
    if reason_id == 3:
        fee = _monthly_fee(_object(roaming))
        if fee is None or balance is None:
            return missing_data("Абонплата не списана, сумму пополнения рассчитать не удалось.")
        checked.extend(("баланс", "размер абонплаты"))
        minimum = (fee - balance + KOPECK).quantize(KOPECK, rounding=ROUND_CEILING)
        if minimum <= 0:
            return missing_data("Статус списания абонплаты не согласуется с данными баланса.")
        return topup(
            f"Абонплата не списалась. Пополните баланс минимум на {_rubles(minimum)}, "
            "затем включите и выключите авиарежим.",
            minimum,
        )
    if reason_id == 4:
        charge_date = _next_charge_date(billing, _object(roaming))
        text = "Пакет интернета исчерпан. Скорость снижена до следующего списания абонплаты."
        if charge_date:
            text += f" Дата списания — {charge_date}."
        buttons = [
            button
            for service_id in (TARIFF_RESTART, EXTRA_INTERNET)
            if (button := _internet_service_button(profile, service_id, "activate")) is not None
        ]
        if not buttons:
            text += " По данным профиля не могу предложить самостоятельное обновление пакета."
            buttons.append(handoff("Пакет интернета исчерпан. Самостоятельное обновление недоступно по профилю."))
        return message(text, *buttons)
    if reason_id == 5:
        minimum = negative_balance_topup(profile)
        assert minimum is not None
        return topup(f"Баланс отрицательный. Пополните его минимум на {_rubles(minimum)}.", minimum)
    if reason_id == 6:
        text = "Услуга «Мобильный интернет» не подключена."
        button = _internet_service_button(profile, MOBILE_INTERNET, "activate")
        if button:
            return message(f"{text} Подключите её, чтобы пользоваться интернетом.", button)
        return message(text, handoff("Услуга «Мобильный интернет» отсутствует и недоступна для подключения."))
    if reason_id == 7:
        text = "Активен «Доступный интернет». С ним работают только Госуслуги и ВКонтакте."
        button = _internet_service_button(profile, ACCESSIBLE_INTERNET, "deactivate")
        if button:
            return message(f"{text} Чтобы открыть остальные сайты, отключите услугу.", button)
        return message(text, handoff("Услуга «Доступный интернет» активна и недоступна для отключения."))
    apn = _apn_from_articles(apn_articles)
    text = "По профилю мобильный интернет доступен. Проверьте в настройках телефона точку доступа (APN)."
    summary = (
        f"Ограничений по профилю не обнаружено. Баланс {_rubles(balance)}, "
        f"в пакете {format(remaining, 'f')} ГБ. Абоненту предложено проверить APN."
    )
    if apn:
        checked.append("настройки APN в базе знаний")
        text += f" Для мобильного интернета в базе знаний указан APN {apn}."
        summary += f" Из базы знаний предложена точка доступа {apn}."
    button = handoff(summary)
    button["label"] = "Не помогло — позвать оператора"
    return message(f"{text} Если это не поможет, позовите оператора.", button)


def internet_cause(profile: dict) -> tuple[int, Decimal | None]:
    """Возвращает причину и минимальное пополнение из действующей диагностики."""
    diagnosis = diagnose_internet(profile)
    if diagnosis.reason_id is None:
        raise ValueError("Недостаточно данных профиля для диагностики интернета")
    return diagnosis.reason_id, diagnosis.top_up_min_rub
