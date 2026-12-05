import json
import os
import unittest
from unittest.mock import patch

import httpx

from services.nlu.main import app


class ModelContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_and_model_reach_the_provider_and_only_a_label_returns(self):
        history = [{"role": "user", "content": "Расскажите про роуминг"}]
        replies = iter(["roaming", "неизвестная метка"])

        def provider(request):
            self.assertEqual(str(request.url), "http://model/v1/chat/completions")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "test-model")
            self.assertEqual(payload["messages"][-2:], history + [{"role": "user", "content": "А в Турции?"}])
            return httpx.Response(200, json={"choices": [{"message": {"content": next(replies)}}]})

        config = {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test-model"}
        with patch.dict(os.environ, config):
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(base_url=app.state.client.base_url, transport=httpx.MockTransport(provider)) as model,
                httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu,
            ):
                query = {"message": "А в Турции?", "history": history}
                with patch.object(app.state, "client", model):
                    valid = await nlu.post("/v1/classify", json=query)
                    invalid = await nlu.post("/v1/classify", json=query)
                self.assertEqual(valid.json(), {"intent": "roaming"})
                self.assertEqual(invalid.json(), {"intent": "unclear"})
