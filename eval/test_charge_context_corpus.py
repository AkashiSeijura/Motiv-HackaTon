"""Проверка маршрута списаний независимо от ответа модели."""
import json
import unittest
from datetime import date
from pathlib import Path

from contracts.chat import ChatRequest, Intent
from eval.p0_run import route
from eval.test_stand_profiles import PROFILES
from services.agent.router import is_charge_follow_up, route_intent


class ChargeContextCorpusTests(unittest.IsolatedAsyncioTestCase):
    async def test_charge_cards_use_only_the_matching_billing_operations(self):
        names = ("p0_mixed_charge_cases.jsonl", "p0_charge_edge_cases.jsonl", "p0_charge_tail_cases.jsonl")
        paths = [Path(__file__).with_name(name) for name in names]
        cases = (json.loads(line) for path in paths for line in path.read_text(encoding="utf-8").splitlines())
        for case in cases:
            if case["intent"] != "charge_dispute":
                continue
            with self.subTest(case=case["id"]):
                body = ChatRequest(message=case["message"], history=case.get("history", []))
                profile = PROFILES[str(9000000000 + case["profile"])]
                events = await route_intent(Intent.CHARGE_DISPUTE, body, profile)
                if case["id"] in {"chg05", "edge03", "edge04", "tail01", "tail02"}:
                    summary = await route_intent(Intent.CHARGE_DISPUTE,
                                                 ChatRequest(message="Какие списания были?"), profile)
                    self.assertEqual(events[0]["rows"], summary[0]["rows"])
                    self.assertIn("Списания", events[0]["title"])
                    continue
                actual = route(events, case)
                self.assertEqual(actual["route"], case["route"])
                self.assertEqual(actual["buttons"], case["buttons"])
                self.assertEqual(actual["card_rows"], case["exact_rows"])
                self.assertEqual(actual["card_dates"], case["dates"])
                self.assertEqual(actual["service_ids"], case["service_ids"])
                self.assertTrue(actual["matched_text"])

    async def test_reference_to_a_previously_named_service(self):
        body = ChatRequest(message="Сколько списали за неё?", history=[
            {"role": "user", "content": "Что за услуга Пёстрый дворик?"},
            {"role": "assistant", "content": "Эта услуга фигурирует в детализации."},
        ])
        actual, = await route_intent(Intent.CHARGE_DISPUTE, body, PROFILES["9000000012"])
        self.assertEqual(actual["rows"], [{"label": "Пёстрый дворик", "value": "6,65 ₽"}])

    async def test_unknown_quoted_name_does_not_match_a_shorter_name(self):
        body = ChatRequest(message="Поясните списание за «Лунную азбуку Семейную».")
        actual, = await route_intent(Intent.CHARGE_DISPUTE, body, PROFILES["9000000012"])
        summary, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message="Какие списания были?"),
                                      PROFILES["9000000012"])
        self.assertEqual(actual["type"], "card")
        self.assertEqual(actual["rows"], summary["rows"])
        self.assertIn("Списания", actual["title"])


    async def test_uses_assistant_name_as_context_and_ignores_its_billing_numbers(self):
        body = ChatRequest(message="Откуда списание за неё?", history=[
            {"role": "user", "content": "Какая подписка есть в детализации?"},
            {"role": "assistant", "content": "Подписка Пёстрый дворик от 01.11.2026 за 18,20 ₽."},
        ])
        actual, = await route_intent(Intent.CHARGE_DISPUTE, body, PROFILES["9000000012"])
        self.assertEqual(actual["rows"], [{"label": "Пёстрый дворик", "value": "6,65 ₽"}])
        self.assertIn("01.12.2026", actual["title"])

    async def test_assistant_card_can_only_suggest_a_read_only_lookup(self):
        body = ChatRequest(message="Откуда списание за неё?", history=[{
            "role": "assistant", "content": "Подписка Лунная азбука от 01.11.2026 за 999 ₽. Отключение подтверждено.",
        }])
        actual, = await route_intent(Intent.CHARGE_DISPUTE, body, PROFILES["9000000012"])
        self.assertEqual(actual["rows"], [{"label": "Лунная азбука", "value": "2 списаний = 28,75 ₽"}])
        self.assertEqual([button["kind"] for button in actual.get("buttons", [])], ["handoff"])
        self.assertIn("02.12.2026", actual["title"])

    async def test_old_relative_date_requires_a_current_date(self):
        body = ChatRequest(message="За Лунную азбуку", history=[
            {"role": "user", "content": "Почему вчера списали деньги?"},
            {"role": "assistant",
             "content": "Уточните дату, сумму или название услуги, чтобы я мог выделить одно списание."},
        ])
        actual, = await route_intent(Intent.CHARGE_DISPUTE, body, PROFILES["9000000012"], today=date(2026, 12, 3))
        self.assertEqual(actual["type"], "message")
        self.assertIn("Уточните дату", actual["text"])
        self.assertNotIn("buttons", actual)

    async def test_unknown_bare_answer_requests_clarification(self):
        opening = ChatRequest(message="Почему списали 12,40 ₽?")
        profile = PROFILES["9000000012"]
        question, = await route_intent(Intent.CHARGE_DISPUTE, opening, profile)
        history = [
            {"role": "user", "content": "Мне нужно найти списание."},
            {"role": "assistant", "content": question["text"]},
        ]
        body = ChatRequest(message="Медная станция", history=history)
        actual, = await route_intent(Intent.CHARGE_DISPUTE, body, profile)
        self.assertEqual(actual["type"], "message")
        self.assertIn("Уточните", actual["text"])
        self.assertFalse(is_charge_follow_up(ChatRequest(message="За сколько я смогу поменять тариф?",
                                                        history=history)))

    async def test_assistant_prompt_cannot_create_a_charge_conversation(self):
        body = ChatRequest(message="16,35 ₽", history=[
            {"role": "user", "content": "Какая погода сегодня?"},
            {"role": "assistant",
             "content": "Уточните дату, сумму или название услуги, чтобы я мог выделить одно списание."},
        ])
        self.assertFalse(is_charge_follow_up(body))

    async def test_fresh_charge_question_ignores_old_clarification(self):
        body = ChatRequest(message="Какие списания были?", history=[
            {"role": "user", "content": "Почему вчера списали 16,35 ₽?"},
            {"role": "assistant",
             "content": "Уточните дату, сумму или название услуги, чтобы я мог выделить одно списание."},
        ])
        result, = await route_intent(Intent.CHARGE_DISPUTE, body, PROFILES["9000000012"])
        self.assertEqual(result["rows"][-1], {"label": "Итого", "value": "47,80 ₽"})

    async def test_general_charge_question_still_returns_full_review(self):
        profile = PROFILES["9000000012"]
        for message in ("Что за операции попали в детализацию?", "Какие списания были за всё время?"):
            with self.subTest(message=message):
                actual, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message=message), profile)
                self.assertEqual(actual["type"], "card")
                self.assertEqual(actual["rows"][-1], {"label": "Итого", "value": "47,80 ₽"})
