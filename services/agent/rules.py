"""Правила получают данные профиля и формируют события для WebView."""
import re
from decimal import Decimal, InvalidOperation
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


def balance_card(profile: dict) -> dict | None:
    try:
        balances = profile["billing"]["balance"]
        if not isinstance(balances, list) or not balances:
            return None
        total = sum(Decimal(str(row["sum"])) for row in balances)
        if not total.is_finite():
            return None
    except (KeyError, TypeError, InvalidOperation):
        return None
    value = format(total, ".2f").replace(".", ",") + " ₽"
    return {"type": "card", "title": "Ваш счёт", "rows": [{"label": "Баланс", "value": value}]}
