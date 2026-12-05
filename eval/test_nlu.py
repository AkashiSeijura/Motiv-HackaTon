import asyncio
import json
import os
import unittest
from unittest.mock import patch

import httpx

from services.nlu.main import app, local_intent


class LocalIntentTests(unittest.TestCase):
    def test_selects_intent_for_common_variants(self):
        cases = {
            "Интернет не работает": "internet_down",
            "Погода какая завтра, и почему нет интернета?": "internet_down",
            "Когда следующее списание абонплаты?": "charge_date",
            "Когда списали деньги вчера?": "charge_dispute",
            "Прошу возместить ошибочное списание": "charge_dispute",
            "Отключите подписку": "deactivate_service",
            "Подключите пакет интернета": "activate_service",
            "Сколько у меня осталось ГБ?": "quota",
            "Сколько у меня осталось минут?": "quota",
            "Сколько SMS доступно?": "quota",
            "Хочу перенести номер": "other_support",
            "Разблокируйте мой номер": "number_block",
            "Как включить режим модема?": "settings",
        }
        for message, intent in cases.items():
            with self.subTest(message=message):
                self.assertEqual(local_intent(message), intent)


class ModelContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_and_model_reach_the_provider_and_only_a_label_returns(self):
        history = [{"role": "user", "content": "Расскажите про роуминг"}]
        replies = iter([("roaming", 0.0039), ("неизвестная метка", "посторонние данные")])

        def provider(request):
            self.assertEqual(str(request.url), "https://api.aitunnel.ru/v1/chat/completions")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "qwen4-35b-a3b")
            self.assertEqual(payload["reasoning"], {"effort": "none"})
            self.assertEqual(payload["messages"][-2:], history + [{"role": "user", "content": "А в Турции?"}])
            content, cost = next(replies)
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                             "usage": {"prompt_tokens": 15, "completion_tokens": 2,
                                                       "cost_rub": cost}})

        config = {"LLM_BASE_URL": "https://api.aitunnel.ru/v1", "LLM_MODEL": "qwen4-35b-a3b"}
        with patch.dict(os.environ, config):
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(base_url=app.state.client.base_url, transport=httpx.MockTransport(provider)) as model,
                httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu,
            ):
                query = {"message": "А в Турции?", "history": history}
                with patch.object(app.state, "client", model):
                    with self.assertLogs("uvicorn.error", level="INFO") as logs:
                        valid = await nlu.post("/v1/classify", json=query, headers={"X-Request-ID": "eval-42"})
                    self.assertTrue(any("result=valid" in record
                                        and "prompt_tokens=15 completion_tokens=2 cost_rub=0.0039 request_id=eval-42" in record
                                        for record in logs.output))
                    with self.assertLogs("uvicorn.error", level="INFO") as logs:
                        invalid = await nlu.post("/v1/classify", json=query)
                    self.assertTrue(any("result=invalid" in record and "cost_rub=None" in record
                                        for record in logs.output))
                    self.assertNotIn("посторонние данные", str(logs.output))
                    self.assertNotIn("неизвестная метка", str(logs.output))
                self.assertEqual(valid.json(), {"intent": "roaming"})
                self.assertEqual(invalid.json(), {"intent": "unclear"})

    async def test_slow_provider_falls_back_to_local_intent(self):
        async def provider(request):
            await asyncio.Event().wait()

        config = {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test-model"}
        with patch.dict(os.environ, config), patch("services.nlu.main.MODEL_TIMEOUT", 0.02):
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(base_url=app.state.client.base_url, transport=httpx.MockTransport(provider)) as model,
                httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu,
            ):
                with patch.object(app.state, "client", model):
                    with self.assertLogs("uvicorn.error", level="INFO") as logs:
                        result = await nlu.post("/v1/classify", json={"message": "Не работает интернет"})
                    self.assertTrue(any("result=timeout_fallback" in record for record in logs.output))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {"intent": "internet_down"})
