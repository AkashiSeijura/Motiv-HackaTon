"""HTTP-контракты WebView → агент и агент → NLU."""
from datetime import date as Date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


# Лимиты по кодовым точкам Unicode. Отправитель — app/src/screens/ChatScreen.js.
CHAT_MESSAGE_MAX_CHARS = 2000
CHAT_TURN_MAX_CHARS = 1200
CHAT_HISTORY_MAX_TURNS = 12


def _strip_text(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("Введите текст")
    return text


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(min_length=1, max_length=CHAT_TURN_MAX_CHARS), AfterValidator(_strip_text)]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    message: Annotated[str, Field(min_length=1, max_length=CHAT_MESSAGE_MAX_CHARS), AfterValidator(_strip_text)]
    history: list[Turn] = Field(default_factory=list, max_length=CHAT_HISTORY_MAX_TURNS)


class Intent(StrEnum):
    INTERNET_DOWN = "internet_down"
    TARIFF = "tariff"
    NO_SIGNAL = "no_signal"
    CHARGE_DISPUTE = "charge_dispute"
    PAYMENT_MISSING = "payment_missing"
    NUMBER_BLOCK = "number_block"
    SLOW_INTERNET = "slow_internet"
    CHANGE_TARIFF = "change_tariff"
    DEACTIVATE_SERVICE = "deactivate_service"
    ROAMING = "roaming"
    SETTINGS = "settings"
    CHARGE_DATE = "charge_date"
    QUOTA = "quota"
    ACTIVATE_SERVICE = "activate_service"
    BALANCE = "balance"
    OFF_TOPIC = "off_topic"
    UNCLEAR = "unclear"
    OTHER_SUPPORT = "other_support"


class Entities(BaseModel):
    """Заявления абонента, а не подтверждённые данные биллинга."""
    model_config = ConfigDict(extra="forbid")
    amount: Decimal | None = Field(default=None, allow_inf_nan=False)
    date: Date | None = None
    service: str | None = Field(default=None, min_length=1, max_length=200)


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Intent
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    secondary_intent: Intent | None = None
    entities: Entities | None = None

    @model_validator(mode="after")
    def validate_secondary(self):
        if self.secondary_intent is not None and (
            self.intent in {Intent.OFF_TOPIC, Intent.UNCLEAR} or self.secondary_intent == self.intent
            or self.secondary_intent in {Intent.OFF_TOPIC, Intent.UNCLEAR}
        ):
            raise ValueError("Дополнительное намерение должно быть другой темой связи")
        return self


class AnswerRequest(BaseModel):
    """Агент → NLU, POST /v1/answer: переформулировать текст правил для абонента.

    draft — текст правил, facts — все числа и даты, которые разрешено упоминать.
    """
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=CHAT_MESSAGE_MAX_CHARS)
    intent: Intent
    draft: str
    facts: dict[str, str]


class AnswerResponse(BaseModel):
    """Ответ модели. Агент показывает его только после проверки, иначе остаётся draft."""
    model_config = ConfigDict(extra="forbid")
    text: str
