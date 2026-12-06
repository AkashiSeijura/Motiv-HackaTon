"""События SSE и кнопки, которые понимает WebView."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, HttpUrl, TypeAdapter


class ReplyButton(BaseModel):
    kind: Literal["reply"]
    label: str
    text: str


class LinkButton(BaseModel):
    kind: Literal["link"]
    label: str
    url: HttpUrl


class TopUpButton(BaseModel):
    kind: Literal["topup"]
    label: str
    amount: float | None = Field(default=None, ge=1, allow_inf_nan=False)


class ServiceButton(BaseModel):
    kind: Literal["service"]
    label: str
    service_id: int = Field(gt=0)
    action: Literal["activate", "deactivate"]


class HandoffDetails(BaseModel):
    summary: str
    question: str | None = None
    checked: list[str] = Field(default_factory=list)
    intent: str | None = None


class HandoffButton(HandoffDetails):
    kind: Literal["handoff"]
    label: str


Button = Annotated[ReplyButton | LinkButton | TopUpButton | ServiceButton | HandoffButton, Field(discriminator="kind")]


class Status(BaseModel):
    type: Literal["status"]
    label: str


class Message(BaseModel):
    type: Literal["message"]
    text: str
    buttons: list[Button] = Field(default_factory=list)


class Row(BaseModel):
    label: str
    value: str


class Card(BaseModel):
    type: Literal["card"]
    title: str
    rows: list[Row]
    buttons: list[Button] = Field(default_factory=list)


class Handoff(HandoffDetails):
    type: Literal["handoff"]


class Error(BaseModel):
    type: Literal["error"]
    text: str


Event = Annotated[Status | Message | Card | Handoff | Error, Field(discriminator="type")]
event_schema = TypeAdapter(Event)


def sse(event: dict) -> str:
    data = event_schema.validate_python(event).model_dump_json(exclude_unset=True)
    return f"data: {data}\n\n"
