"""Маршрутизирует намерения чата и переводит результаты правил в события."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import partial
from inspect import isawaitable

from contracts.chat import CHAT_MESSAGE_MAX_CHARS, ChatRequest, Entities, Intent
from services.agent import rules
from services.agent.answer_check import number_tokens
from services.agent.charge_context import is_charge_clarification, is_service_reference, select_charges


_SUMMARY_LIMIT = 4000
_BILLING_TZ = timezone(timedelta(hours=5))
_PICK_CHARGE = "Уточните дату, сумму или название услуги, чтобы я мог выделить одно списание."
_NO_CHARGE_PREFIX = "По указанным данным не нашёл списания в доступной детализации."
_NO_CHARGE = f"{_NO_CHARGE_PREFIX} Уточните название услуги, дату или сумму."
_CHARGE_QUESTION = re.compile(
    r"\b(?:спис(?:ал\w*|ан\w*|ыва\w*)|детализац\w*|(?:сняли|ушли|удержали)\s+деньги)\b", re.I,
)
_APN_FAILED = re.compile(
    r"(?:(?:проверил[аи]?|настроил[аи]?)\s+apn\s*[,—-]?\s*)?"
    r"(?:(?:это\s+)?не\s+помогло|(?:интернет\s+)?вс[её]\s+равно\s+не\s+работает|"
    r"интернета\s+вс[её]\s+равно\s+нет)",
    re.IGNORECASE,
)
_NON_INTERNET_APN = re.compile(r"\b(?:mms|wap|ims|ммс)\b|мультимедийн", re.IGNORECASE)

# Явная просьба позвать человека. Короткое сообщение без другого вопроса: «позовите оператора», «живого человека».
_OPERATOR_REQUEST = re.compile(
    r"\b(?:оператор\w*|специалист\w*|сотрудник\w*|консультант\w*|жив\w+\s+(?:человек\w*|люд\w*)|"
    r"(?:с\s+)?человек(?:ом|у)?)\b",
    re.IGNORECASE,
)
_OPERATOR_VERB = re.compile(
    r"\b(?:позов\w*|позвать|позвоните|соедин\w*|переключ\w*|свяж\w*|нуж(?:ен|на|но)|хочу|дай(?:те)?|"
    r"можно|верните|поговорить|пообщаться)\b",
    re.IGNORECASE,
)
_OPERATOR_SUMMARY = "Абонент просит соединить его с оператором."

_KB_FRAGMENT_CHARS = 600
# Справка стенда ищет по словам и часто поднимает статьи о роуминге или межгороде на вопрос «нет связи».
# Статью с такой темой в заголовке показываем, только если абонент сам о ней спросил.
_KB_SIDE_TOPICS = ("роуминг", "междугород", "международ", "тариф", "охлажден", "марафон", "безлимит")
_KB_BOILERPLATE = re.compile(r"\s*ENIGMA HACK\s*[—-]\s*публичные статьи\s*", re.IGNORECASE)
_KB_STATUS = "Ищу ответ в справке…"
# Намерения, которые отвечают по базе знаний, и тема запроса к ней.
_KB_TOPICS = {
    Intent.ROAMING: "роуминг",
    Intent.SETTINGS: "настройки телефона",
    Intent.CHANGE_TARIFF: "смена тарифа",
    Intent.NO_SIGNAL: "нет сети",
}
_NO_SIGNAL = "Абонент сообщает, что нет сигнала сети."
_NO_SIGNAL_TRANSFER = "Причину, по которой нет сети, проверит оператор. Передаю ему ваш вопрос и то, что я уже проверил."

APNLoader = Callable[[], Awaitable[tuple[dict, ...]]]
# Поиск по базе знаний стенда с токеном текущего запроса. При сбое или таймауте возвращает пустой кортеж.
KBSearch = Callable[[str], Awaitable[tuple[dict, ...]]]


@dataclass(frozen=True)
class _Context:
    intent: Intent
    body: ChatRequest
    profile: dict
    has_profile: bool
    today: date
    owner_checked: bool
    load_apn: APNLoader | None
    search_kb: KBSearch | None = None
    entities: Entities | None = None
    captcha_url: str | None = None


def _is_apn_prompt(text: str) -> bool:
    text = text.casefold()
    return "точку доступа (apn)" in text and "оператор" in text


def is_apn_follow_up(body: ChatRequest) -> bool:
    if not body.history or body.history[-1].role != "assistant":
        return False
    message = body.message.strip(" .!?…")
    return _is_apn_prompt(body.history[-1].content) and _APN_FAILED.fullmatch(message) is not None


def _own_charge_prompt(content: str) -> bool:
    return content == _PICK_CHARGE or content.startswith(_NO_CHARGE_PREFIX)


def _charge_prompt(content: str) -> bool:
    return _own_charge_prompt(content) or bool(
        re.search(r"\bуточните\b.*\b(?:операци\w*|списани\w*)\b", content, re.I)
    )


_CHARGES_CARD = "Списания из детализации"


def _after_charges_card(body: ChatRequest) -> bool:
    # Приложение кладёт карточку в историю как заголовок и строки. «За гороскоп» после неё уточняет списание,
    # а без контекста модель видит в этом постороннюю тему.
    return any(turn.role == "assistant" and turn.content.startswith(_CHARGES_CARD) for turn in body.history[-3:])


def is_charge_follow_up(body: ChatRequest) -> bool:
    if not body.history or not is_charge_clarification(body.message):
        return False
    if _after_charges_card(body):
        return True
    return (
        len(body.history) >= 2
        and body.history[-1].role == "assistant"
        and _own_charge_prompt(body.history[-1].content)
        and any(_CHARGE_QUESTION.search(turn) for turn in _charge_history(body))
    )


def _handoff(summary: str, checked: tuple[str, ...] = ()) -> dict:
    return {"type": "handoff", "summary": summary, "checked": list(checked)}


def _complete_handoff(event: dict, context: _Context) -> dict:
    checked = list(event.get("checked") or ())
    if context.has_profile:
        checked.append("профиль абонента")
    if context.owner_checked:
        checked.append("владелец номера")
    facts = []
    if context.intent != Intent.CHARGE_DISPUTE:
        card = rules.balance_card(context.profile)
        if card is not None:
            facts.append(f"баланс {card['rows'][0]['value']}")
        tariff = context.profile
        for key in ("billing", "tariff", "tariffPlan"):
            value = tariff.get(key)
            tariff = value if isinstance(value, dict) else {}
        name = tariff.get("name")
        if isinstance(name, str) and name.strip():
            facts.append(f"тариф «{name.strip()[:120]}»")
    summary = event["summary"]
    if facts:
        summary += " В профиле указаны " + ", ".join(facts) + "."
    return {
        **event,
        "question": (event.get("question") or context.body.message)[:CHAT_MESSAGE_MAX_CHARS],
        "summary": summary[:_SUMMARY_LIMIT],
        "checked": list(dict.fromkeys(checked)),
        "intent": context.intent.value,
    }


def _with_handoff_context(event: dict, context: _Context) -> dict:
    if event.get("type") == "handoff":
        return _complete_handoff(event, context)
    if "buttons" in event:
        return {
            **event,
            "buttons": [
                _complete_handoff(button, context) if button.get("kind") == "handoff" else button
                for button in event["buttons"]
            ],
        }
    return event


def is_operator_request(body: ChatRequest) -> bool:
    """Короткая явная просьба позвать человека («позовите оператора»). Модель для неё не нужна.

    Одно слово «Специалист» или «Оператор» кейс считает запросом без сути: такое сообщение идёт в уточнение,
    где есть темы и кнопка «Позвать оператора».
    """
    text = body.message.strip(" .!?…")
    if not text or len(text.split()) > 8 or not _OPERATOR_REQUEST.search(text):
        return False
    return _OPERATOR_VERB.search(text) is not None


def _other_support(context: _Context) -> list[dict]:
    if not is_operator_request(context.body):
        return [_handoff("Для решения вопроса по услугам Мотива нужна помощь оператора.")]
    # Если абонент уже задавал вопрос, оператору важнее он, а не сама просьба позвать человека.
    question = next((turn.content for turn in reversed(context.body.history) if turn.role == "user"), None)
    event = _handoff(_OPERATOR_SUMMARY)
    if question:
        event["question"] = question[:CHAT_MESSAGE_MAX_CHARS]
    return [event]


def _off_topic(context: _Context) -> list[dict]:
    return [{"type": "message", "text": "Я помогаю с услугами Мотива. Что проверить по вашему номеру?"}]


def _unclear(context: _Context) -> list[dict]:
    return [{
        "type": "message",
        "text": "Что хотите проверить?",
        "buttons": [
            {"kind": "reply", "label": "Баланс", "text": "Проверь баланс"},
            {"kind": "reply", "label": "Интернет", "text": "Не работает интернет"},
            {"kind": "reply", "label": "Списания", "text": "Почему списали деньги?"},
            {"kind": "handoff", "label": "Позвать оператора", "summary": _OPERATOR_SUMMARY},
        ],
    }]


def _operator(summary: str, context: _Context) -> list[dict]:
    return [_handoff(summary)]


def _card(rule: str, context: _Context) -> list[dict]:
    render = getattr(rules, rule)
    card = render(context.profile)
    if card is not None:
        return [card]
    text = "Стенд не вернул данные для ответа. Передать вопрос оператору?"
    if context.intent == Intent.BALANCE:
        text = "Стенд не вернул полный баланс. Передать вопрос оператору?"
    return [{
        "type": "message",
        "text": text,
        "buttons": [{
            "kind": "handoff",
            "label": "Позвать оператора",
            "summary": "В профиле недостаточно данных для ответа на вопрос абонента.",
        }],
    }]


def _service(action: str, context: _Context) -> list[dict]:
    return rules.service_offer(context.profile, action, context.body.message)


def _apn_articles(articles: tuple[dict, ...]) -> tuple[dict, ...]:
    return tuple(
        article for article in articles
        if not any(
            isinstance(value := article.get(field), str) and _NON_INTERNET_APN.search(value)
            for field in ("title", "section", "text")
        )
    )


def _score(article: dict) -> float:
    score = article.get("score")
    return float(score) if isinstance(score, int | float) and not isinstance(score, bool) else 0.0


def _shorten(text: str, limit: int = _KB_FRAGMENT_CHARS) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind("\n"))
    if end >= limit // 2:
        return cut[:end + 1].rstrip()
    return cut.rsplit(None, 1)[0] + "…"


def _fragment(article: dict) -> str:
    title = _KB_BOILERPLATE.sub("", str(article.get("title") or "")).strip()
    section = _KB_BOILERPLATE.sub("", str(article.get("section") or "")).strip()
    head = " — ".join(part for part in (title, section if section != title else "") if part)
    text = _shorten(article["text"])
    return f"**{head}**\n{text}" if head else text


def kb_query(intent: Intent, body: ChatRequest) -> str | None:
    """Запрос к справке для намерения. От профиля он не зависит, поэтому main.py запускает поиск сразу после NLU."""
    topic = _KB_TOPICS.get(intent)
    return f"{topic} {body.message}" if topic else None


async def _kb_answer(context: _Context) -> str | None:
    """1–2 лучших фрагмента справки текстом. None, если поиска нет или он ничего не нашёл."""
    query = kb_query(context.intent, context.body)
    if context.search_kb is None or query is None:
        return None
    found = await context.search_kb(query)
    asked = f"{_KB_TOPICS[context.intent]} {context.body.message}".casefold()

    def on_topic(article: dict) -> bool:
        title = f"{article.get('title') or ''} {article.get('section') or ''}".casefold()
        topics = [topic for topic in _KB_SIDE_TOPICS if topic in title]
        return not topics or any(topic in asked for topic in topics)

    fragments = sorted(
        (article for article in found
         if isinstance(article.get("text"), str) and article["text"].strip() and on_topic(article)),
        key=_score, reverse=True,
    )
    if not fragments:
        return None
    # Второй фрагмент показываем, только если он почти так же релевантен, как первый.
    best = fragments[:1] + [article for article in fragments[1:2] if _score(article) >= _score(fragments[0]) / 2]
    return "\n\n".join(_fragment(article) for article in best)


async def _reference(subject: str, context: _Context) -> list[dict]:
    """Ответ из справки и кнопка оператора: абонент сам решает, нужна ли передача."""
    articles = await _kb_answer(context)
    if articles:
        text = f"Вот что есть в справке Мотива:\n\n{articles}\n\nЕсли это не ответ на ваш вопрос, позовите оператора."
        summary, checked = f"{subject} Ответа из справки абоненту не хватило.", ["база знаний"]
    else:
        text = "В справке не удалось подтвердить ответ на этот вопрос. Могу передать его оператору."
        summary, checked = f"{subject} Подтверждённого ответа из справки нет.", []
    return [{
        "type": "message",
        "text": text,
        "buttons": [{"kind": "handoff", "label": "Позвать оператора", "summary": summary, "checked": checked}],
    }]


_INTERNET_SETTINGS = re.compile(r"интернет|\bapn\b|точк\w*\s+доступа|мобильн\w*\s+данн", re.IGNORECASE)


async def _settings(context: _Context) -> list[dict]:
    # «Как настроить интернет»: сначала причины из профиля, затем APN из справки, как в маршруте интернета.
    if _INTERNET_SETTINGS.search(context.body.message):
        return await _internet(context)
    return await _reference("Абонент просит помочь с настройками телефона или модема.", context)


async def _change_tariff(context: _Context) -> list[dict]:
    # На стенде нет метода смены тарифа: после справки вопрос сразу уходит оператору.
    articles = await _kb_answer(context)
    text = "Сменить тариф в чате нельзя, это делает оператор. Передаю ему ваш вопрос и то, что я уже проверил."
    if articles:
        text = f"Вот что есть в справке Мотива о смене тарифа:\n\n{articles}\n\n{text}"
    return [
        {"type": "message", "text": text},
        _handoff("Абонент хочет сменить тариф.", ("база знаний",) if articles else ()),
    ]


def _payments(context: _Context) -> list[dict]:
    return rules.payment_status(context.profile)


async def _no_signal(context: _Context) -> list[dict]:
    """При минусовом балансе предлагает пополнение на сумму из правил, иначе после справки передаёт оператору."""
    amount = rules.negative_balance_topup(context.profile)
    articles = await _kb_answer(context)
    reference = f"Вот что есть в справке Мотива:\n\n{articles}" if articles else None
    kb_checked = ("база знаний",) if articles else ()
    if amount is None:
        parts = [reference] if reference else []
        if rules.balance_card(context.profile) is None:
            parts.append("По данным профиля не удалось проверить баланс.")
        explained = [{"type": "message", "text": "\n\n".join([*parts, _NO_SIGNAL_TRANSFER])}] if parts else []
        # Без справки событие handoff идёт одно: объяснение перед ним добавляет main.py.
        return [*explained, _handoff(_NO_SIGNAL, kb_checked)]
    rubles = rules._rubles(amount)
    text = f"Баланс отрицательный, поэтому связь может не работать. Пополните его минимум на {rubles}."
    if reference:
        text += f"\n\n{reference}"
    text += "\n\nЕсли после пополнения связь не появится, позовите оператора."
    return [{
        "type": "message",
        "text": text,
        "buttons": [
            {"kind": "topup", "label": f"Пополнить на {rubles}", "amount": amount},
            {
                "kind": "handoff",
                "label": "Позвать оператора",
                "summary": f"{_NO_SIGNAL} Баланс отрицательный, абоненту предложено пополнить его минимум на {rubles}.",
                "checked": ["баланс", *kb_checked],
            },
        ],
    }]


async def _internet(context: _Context) -> list[dict]:
    diagnosis = rules.diagnose_internet(context.profile, captcha_url=context.captcha_url)
    if isinstance(diagnosis, list):
        return diagnosis
    if diagnosis.reason_id == 8 and is_apn_follow_up(context.body):
        summary = diagnosis.event["buttons"][0]["summary"]
        if "apn" in context.body.message.casefold():
            summary += " Абонент сообщил, что проверка APN не восстановила интернет."
        else:
            summary += " Абонент сообщил, что рекомендация не помогла."
        return [_handoff(summary, diagnosis.checked)]
    if diagnosis.reason_id == 8 and context.load_apn is not None:
        articles = _apn_articles(await context.load_apn())
        diagnosis = rules.diagnose_internet(context.profile, apn_articles=articles)
    return [diagnosis.event]


def _charge_history(body: ChatRequest) -> tuple[str, ...]:
    turns = []
    awaiting = is_service_reference(body.message)
    for turn in reversed(body.history):
        if turn.role == "assistant":
            if not _charge_prompt(turn.content) and (turns or not awaiting):
                break
            awaiting = True
        elif awaiting:
            turns.append(turn.content)
            awaiting = False
        else:
            break
    return tuple(turns)


def _charges(context: _Context) -> list[dict]:
    message = context.body.message
    refund = rules.CHARGE_REVIEW.search(message) is not None
    history = context.body.history
    assistant_context = history[-1].content if history and history[-1].role == "assistant" else ""
    previous_messages = _charge_history(context.body)
    clarification = is_charge_clarification(message)
    awaiting_clarification = (
        (clarification or not _CHARGE_QUESTION.search(message)) and _charge_prompt(assistant_context)
        and any(_CHARGE_QUESTION.search(turn) for turn in previous_messages)
    )
    filters_from_history = previous_messages if awaiting_clarification and clarification else ()
    if (refund and not _CHARGE_QUESTION.search(message) and len(history) >= 2
            and assistant_context.startswith(_CHARGES_CARD) and history[-2].role == "user"):
        filters_from_history = (history[-2].content,)
    selected = select_charges(
        context.profile, message, context.today,
        previous_messages=filters_from_history,
        name_context=previous_messages,
        assistant_name_hint=assistant_context,
        awaiting_clarification=awaiting_clarification and not refund, entities=context.entities,
    )
    if refund:
        if selected.ambiguous_filters:
            return [_handoff("Абонент просит оспорить списание или вернуть деньги. Не удалось выделить одну операцию.")]
        return [rules.explain_charges(selected.profile, message)]
    if selected.ambiguous_filters:
        return [{"type": "message", "text": _PICK_CHARGE}]
    if selected.has_filter and selected.positive_operations == 0:
        return [{"type": "message", "text": _NO_CHARGE}]
    result = rules.explain_charges(selected.profile, message)
    if selected.read_only and isinstance(result, dict) and result["type"] == "card":
        result = {**result, "buttons": [button for button in result.get("buttons", ()) if button["kind"] != "service"]}
    if selected.dates and isinstance(result, dict) and result["type"] == "card":
        days = sorted(selected.dates)
        dates = (", ".join(day.strftime("%d.%m.%Y") for day in days) if len(days) <= 2
                 else f"{days[0]:%d.%m.%Y}–{days[-1]:%d.%m.%Y}")
        result = {**result, "title": f"{result['title']} за {dates}"}
    return result if isinstance(result, list) else [result]


_PRICE_QUESTION = re.compile(r"\b(?:сколько\s+стоит|стоимость|цена|почем)\w*", re.IGNORECASE)
_TOPUP_QUESTION = re.compile(r"\bпополн\w*", re.IGNORECASE)
_PAYMENT_PROBLEM = re.compile(r"\bне\s+(?:приш\w*|поступ\w*|зачисл\w*|дош\w*|отобража\w*)|\bпропал\w*", re.IGNORECASE)
_TOPUP_PLACE = re.compile(r"\b(?:где|как|куда|хочу|можно|чем|через)\b", re.IGNORECASE)


def _price_answer(context: _Context) -> list[dict] | None:
    """«Сколько стоит перезагрузка?»: цена и кнопка той единственной услуги, о которой спросили."""
    if not _PRICE_QUESTION.search(context.body.message):
        return None
    events = rules.service_offer(context.profile, "activate", context.body.message)
    buttons = [button for event in events for button in event.get("buttons", ()) if button["kind"] == "service"]
    if len(events) != 1 or len(buttons) != 1 or " за " not in buttons[0]["label"]:
        return None
    price = buttons[0]["label"].rsplit(" за ", 1)[1]
    text = f"Стоимость: {price}. Подключить можно кнопкой ниже, понадобится код из SMS."
    return [{**events[0], "text": text}]


def _topup_answer(context: _Context) -> list[dict] | None:
    """«Где пополнить?»: кнопка пополнения, при минусе с минимальной суммой. Платит сам абонент."""
    message = context.body.message
    if not _TOPUP_QUESTION.search(message) or _PAYMENT_PROBLEM.search(message) or not _TOPUP_PLACE.search(message):
        return None
    amount = rules.negative_balance_topup(context.profile)
    if amount is None:
        return [{"type": "message", "text": "Пополнить баланс можно прямо здесь: нажмите кнопку и выберите сумму.",
                 "buttons": [{"kind": "topup", "label": "Пополнить баланс"}]}]
    rubles = rules._rubles(amount)
    return [{"type": "message",
             "text": f"Пополнить можно прямо здесь. Чтобы связь заработала, нужно минимум {rubles}.",
             "buttons": [{"kind": "topup", "label": f"Пополнить на {rubles}", "amount": amount}]}]


# Вопросы о цене и пополнении модель часто относит к общим темам. Для них есть точный ответ из профиля.
_DIRECT_ANSWERS = {
    Intent.OTHER_SUPPORT: (_topup_answer, _price_answer),
    Intent.ACTIVATE_SERVICE: (_price_answer,),
    Intent.INTERNET_DOWN: (_price_answer,),
    Intent.SLOW_INTERNET: (_price_answer,),
    Intent.TARIFF: (_price_answer,),
    Intent.PAYMENT_MISSING: (_topup_answer,),
    Intent.BALANCE: (_topup_answer,),
}

_Route = Callable[[_Context], list[dict] | Awaitable[list[dict]]]
_ROUTES: dict[Intent, _Route] = {
    Intent.INTERNET_DOWN: _internet,
    Intent.TARIFF: partial(_card, "tariff_card"),
    Intent.NO_SIGNAL: _no_signal,
    Intent.CHARGE_DISPUTE: _charges,
    Intent.PAYMENT_MISSING: _payments,
    # Смену статуса номера по AGENTS.md выполняет только оператор.
    Intent.NUMBER_BLOCK: partial(_operator, "Абонент просит проверить или изменить статус номера."),
    Intent.SLOW_INTERNET: _internet,
    Intent.CHANGE_TARIFF: _change_tariff,
    Intent.DEACTIVATE_SERVICE: partial(_service, "deactivate"),
    Intent.ROAMING: partial(_reference, "Вопрос абонента о роуминге."),
    Intent.SETTINGS: _settings,
    Intent.CHARGE_DATE: partial(_card, "charge_date_card"),
    Intent.QUOTA: partial(_card, "quota_card"),
    Intent.ACTIVATE_SERVICE: partial(_service, "activate"),
    Intent.BALANCE: partial(_card, "balance_card"),
    Intent.OFF_TOPIC: _off_topic,
    Intent.UNCLEAR: _unclear,
    Intent.OTHER_SUPPORT: _other_support,
}

PROFILELESS_INTENTS = {Intent.OFF_TOPIC, Intent.UNCLEAR}
_PROFILE_STATUSES = {
    Intent.INTERNET_DOWN: "Проверяю интернет…",
    Intent.SLOW_INTERNET: "Проверяю интернет…",
    Intent.CHARGE_DISPUTE: "Проверяю списания…",
    Intent.PAYMENT_MISSING: "Проверяю платежи…",
    Intent.NO_SIGNAL: "Проверяю баланс…",
    Intent.BALANCE: "Проверяю баланс…",
    Intent.ROAMING: _KB_STATUS,
    Intent.SETTINGS: _KB_STATUS,
    Intent.CHANGE_TARIFF: _KB_STATUS,
}


def profile_status(intent: Intent) -> str:
    return _PROFILE_STATUSES.get(intent, "Проверяю профиль…")


def rewritable_message(events: list[dict]) -> int | None:
    """Индекс сообщения правил, текст которого может переформулировать модель, или None.

    Не переписываются ответы с передачей оператору, уточнения с вариантами ответа и тексты, по которым
    маршрутизатор узнаёт продолжение диалога в истории (точное сравнение с _PICK_CHARGE и _NO_CHARGE, подсказка APN).
    """
    if any(event["type"] == "handoff" for event in events):
        return None
    for index, event in enumerate(events):
        if event["type"] != "message":
            continue
        if event["text"] in {_PICK_CHARGE, _NO_CHARGE} or _is_apn_prompt(event["text"]):
            continue
        if any(button.get("kind") == "reply" for button in event.get("buttons", ())):
            continue
        return index
    return None


# Значения карточек правил, которые модель может упомянуть в ответе по намерению. Остальным профиль не нужен.
_INTERNET_FACTS = ("balance_card", "tariff_card", "charge_date_card", "quota_card")
_ANSWER_FACT_CARDS = {
    Intent.INTERNET_DOWN: _INTERNET_FACTS,
    Intent.SLOW_INTERNET: _INTERNET_FACTS,
    Intent.NO_SIGNAL: ("balance_card",),
}


def answer_facts(intent: Intent, profile: dict, event: dict) -> dict[str, str]:
    """Все числа и даты, которые разрешено упомянуть: значения карточек правил, подписи кнопок, числа draft."""
    facts = {}
    for name in _ANSWER_FACT_CARDS.get(intent, ()):
        card = getattr(rules, name)(profile)
        for row in card["rows"] if card else ():
            facts.setdefault(row["label"], row["value"])
    labels = [button["label"] for button in event.get("buttons", ()) if any(char.isdigit() for char in button["label"])]
    for number, label in enumerate(labels, 1):
        facts[f"Кнопка {number}"] = label
    if tokens := number_tokens(event["text"]):
        facts["Числа из черновика"] = "; ".join(tokens)
    return facts


async def route_intent(
    intent: Intent,
    body: ChatRequest,
    profile: dict | None,
    *,
    owner_checked: bool = False,
    load_apn: APNLoader | None = None,
    search_kb: KBSearch | None = None,
    today: date | None = None,
    entities: Entities | None = None,
    captcha_url: str | None = None,
) -> list[dict]:
    context = _Context(
        intent, body, profile or {}, profile is not None, today or datetime.now(_BILLING_TZ).date(),
        owner_checked, load_apn, search_kb, entities, captcha_url,
    )
    events = None
    if context.has_profile and not is_operator_request(body):
        events = next(filter(None, (answer(context) for answer in _DIRECT_ANSWERS.get(intent, ()))), None)
    if events is None:
        result = _ROUTES[intent](context)
        events = await result if isawaitable(result) else result
    return [_with_handoff_context(event, context) for event in events]


# Бонус кейса: агент сам замечает проблему при открытии приложения. Причина и сумма — из той же
# диагностики, что и в чате; плашка ведёт в чат с сообщением «Не работает интернет».
_PROACTIVE_TEXTS = {
    1: "В вашем регионе действуют ограничения: работают сервисы из белого списка.",
    2: "На SIM действует период охлаждения, мобильный интернет ограничен.",
    3: "Абонплата не списалась. Пополните баланс минимум на {amount}.",
    4: "Пакет интернета закончился, скорость снижена до следующего списания абонплаты.",
    5: "Баланс отрицательный. Пополните его минимум на {amount}.",
    6: "Услуга «Мобильный интернет» не подключена.",
    7: "Активен «Доступный интернет»: работают только Госуслуги и ВКонтакте.",
}


def proactive_hint(profile: dict) -> dict | None:
    """Плашка для главного экрана или None, если по профилю с интернетом всё в порядке."""
    diagnosis = rules.diagnose_internet(profile)
    text = _PROACTIVE_TEXTS.get(diagnosis.reason_id)
    if text is None:
        return None
    if "{amount}" in text:
        if diagnosis.top_up_min_rub is None:
            return None
        text = text.format(amount=rules._rubles(diagnosis.top_up_min_rub))
    return {
        "title": "Похоже, не работает интернет",
        "text": text,
        "message": "Не работает интернет",
        "button": "Проверить",
    }
