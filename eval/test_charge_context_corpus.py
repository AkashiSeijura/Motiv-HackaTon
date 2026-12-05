"""Проверка маршрута списаний независимо от ответа модели."""
import json
import unittest
from pathlib import Path

from contracts.chat import ChatRequest, Intent
from eval.p0_run import route
from eval.test_stand_profiles import PROFILES
from services.agent.router import route_intent


class ChargeContextCorpusTests(unittest.IsolatedAsyncioTestCase):
    async def test_charge_cards_use_only_the_matching_billing_operations(self):
        path = Path(__file__).with_name("p0_mixed_charge_cases.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines():
            case = json.loads(line)
            if case["intent"] != "charge_dispute":
                continue
            with self.subTest(case=case["id"]):
                body = ChatRequest(message=case["message"], history=case.get("history", []))
                profile = PROFILES[str(9000000000 + case["profile"])]
                actual = route(await route_intent(Intent.CHARGE_DISPUTE, body, profile), case)
                self.assertEqual(actual["route"], case["route"])
                self.assertEqual(actual["buttons"], case["buttons"])
                self.assertEqual(actual["card_rows"], case["exact_rows"])
                self.assertEqual(actual["card_dates"], case["dates"])
                self.assertEqual(actual["service_ids"], case["service_ids"])
                self.assertTrue(actual["matched_text"])
