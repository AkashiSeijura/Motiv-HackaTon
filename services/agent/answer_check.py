"""Проверка ответа модели перед показом абоненту.

Модель только переформулирует текст правил (draft). Ответ отклоняется, если в нём есть число или дата не из draft
и facts, чужая письменность, обрыв, зацикливание, обещание, которое агент выполнить не может, или ссылка не из
draft. Тогда агент показывает draft. Коды причин попадают в журнал вместо текста.
"""
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from decimal import Decimal

MAX_CHARS = 600

EMPTY = "empty"
TOO_LONG = "too_long"
FOREIGN_SCRIPT = "foreign_script"
NO_CYRILLIC = "no_cyrillic"
TRUNCATED = "truncated"
REPEATED = "repeated"
PROMISE = "promise"
UNKNOWN_LINK = "unknown_link"
UNKNOWN_NUMBER = "unknown_number"

# Пробелы между разрядами: обычный, неразрывный, тонкий и узкий неразрывный («1 000» = «1000»).
_GROUP_SPACE = "    "
_DATE = re.compile(r"(?<!\d)(?:(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})|(\d{4})-(\d{1,2})-(\d{1,2}))(?!\d)")
_NUMBER = re.compile(rf"(?<!\d)(\d{{1,3}}(?:[{_GROUP_SPACE}]\d{{3}})+|\d+)(?:[.,](\d+))?(?!\d)")
# Минус стоит вплотную к числу и не продолжает слово или диапазон («1-2»), либо записан словом.
_MINUS = re.compile(r"(?:(?<!\w)[-−–]|\bминус\s+)$", re.IGNORECASE)

# Знаки вне букв и цифр: Basic Latin и Latin-1, общая пунктуация, валюты, стрелки.
_SYMBOL_RANGES = ((0x0020, 0x00FF), (0x2000, 0x206F), (0x20A0, 0x20CF), (0x2190, 0x21FF))
_SYMBOLS = frozenset("№−")
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)

_CLOSERS = ")]»\"'”’*_`"
_ENDINGS = frozenset(".!?…")
_SENTENCE_END = re.compile(r"[.!?…]+(?:\s+|$)|\n+")

# Действия и обещания, которых агент дать не может: возврат денег, изменения от первого лица, роль сотрудника.
_PROMISE = re.compile(
    r"\b(?:верн(?:у|ем|ут|утся)|возвра(?:щу|тим)|компенсиру(?:ю|ем)|(?:от|под)ключ(?:у|им)"
    r"|пополн(?:ю|им)|разблокиру(?:ю|ем)|начисл(?:ю|им))\b"
    r"|\bя\s+(?:[—–-]\s*)?(?:(?:ваш|живой|настоящий|являюсь)\s+)*(?:оператор|администратор|человек)(?:ом)?\b"
)
_LINK = re.compile(
    r"(?:https?://|www\.)[^\s)\]>»\"']+|\b(?:[a-zа-яё0-9-]+\.)+(?:[a-z]{2,}|рф)\b",
    re.IGNORECASE,
)
_LINK_TAIL = ".,!?:;…"


def _plain(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _values(text: str) -> list[tuple[tuple, str]]:
    """Числа и даты текста: нормализованное значение и исходное написание в порядке появления."""
    found = []

    def date(match: re.Match) -> str:
        if match[1]:
            day, month, year = int(match[1]), int(match[2]), int(match[3])
            year += 2000 if year < 100 else 0
        else:
            year, month, day = int(match[4]), int(match[5]), int(match[6])
        found.append((match.start(), ("date", day, month, year), match[0]))
        # Дату заменяем пробелами той же длины, чтобы её части не прочитались как числа.
        return " " * len(match[0])

    rest = _DATE.sub(date, text)
    for match in _NUMBER.finditer(rest):
        digits = re.sub(f"[{_GROUP_SPACE}]", "", match[1])
        value = Decimal(f"{digits}.{match[2]}" if match[2] else digits)
        if _MINUS.search(rest, 0, match.start()):
            value = -value
        found.append((match.start(), ("number", value), match[0]))
    found.sort(key=lambda item: item[0])
    return [(value, raw) for _, value, raw in found]


def number_tokens(text: str) -> list[str]:
    """Числа и даты текста в исходном написании, без повторов."""
    return list(dict.fromkeys(raw for _, raw in _values(text)))


def _allowed(texts: Iterable[str]) -> set[tuple]:
    allowed = set()
    for text in texts:
        for value, _ in _values(text):
            allowed.add(value)
            # Знак может передаваться словами («долг 17,35 ₽»), а выдуманный минус всё равно отклоняется.
            if value[0] == "number":
                allowed.add(("number", abs(value[1])))
    return allowed


def _foreign(char: str) -> bool:
    """Символ вне кириллицы, латиницы, цифр ASCII и обычных знаков: иероглифы, эмодзи, невидимые символы."""
    if char in "\n\r\t":
        return False
    category = unicodedata.category(char)
    if category.startswith("L"):
        return not unicodedata.name(char, "").startswith(("LATIN ", "CYRILLIC "))
    if category.startswith("N"):
        return not "0" <= char <= "9"
    if category[0] in "PSZ" and category not in {"Zl", "Zp"}:
        code = ord(char)
        return char not in _SYMBOLS and not any(low <= code <= high for low, high in _SYMBOL_RANGES)
    return True


def _truncated(text: str) -> bool:
    return text.rstrip().rstrip(_CLOSERS)[-1:] not in _ENDINGS


def _repeated(text: str) -> bool:
    plain = _plain(text)
    phrases = Counter(" ".join(re.findall(r"\w+", part)) for part in _SENTENCE_END.split(plain))
    phrases.pop("", None)
    words = re.findall(r"\w+", plain)
    trigrams = Counter(zip(words, words[1:], words[2:]))
    return any(count >= 3 for count in (*phrases.values(), *trigrams.values()))


def check_answer(text: str, draft: str, facts: Mapping[str, str]) -> str | None:
    """Код причины, по которой ответ модели нельзя показать абоненту, или None."""
    if not text.strip():
        return EMPTY
    if len(text) > MAX_CHARS:
        return TOO_LONG
    if any(_foreign(char) for char in text):
        return FOREIGN_SCRIPT
    if not _CYRILLIC.search(text):
        return NO_CYRILLIC
    if _truncated(text):
        return TRUNCATED
    if _repeated(text):
        return REPEATED
    if _PROMISE.search(_plain(text)):
        return PROMISE
    known = draft.casefold()
    if any(link.rstrip(_LINK_TAIL).casefold() not in known for link in _LINK.findall(text)):
        return UNKNOWN_LINK
    allowed = _allowed((draft, *facts.values()))
    if any(value not in allowed for value, _ in _values(text)):
        return UNKNOWN_NUMBER
    return None
