"""llm.py cost estimate and per-run call log (fake Mistral client, Langfuse off). No network."""
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from fenetre import config, llm


def chat_resp(model, p, c):
    return NS(model=model, usage=NS(model_dump=lambda **k: {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}),
              choices=[NS(finish_reason="stop", message=NS(content="ok", tool_calls=None))],
              model_dump=lambda **k: {"model": model})


class HTTPErr(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


class CostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        s = config.get_settings()
        self.patches = [mock.patch.object(config, "_cached", s.__class__(**{**s.__dict__, "experiments_dir": self.tmp.name,
                                                                             "langfuse_public_key": None, "llm_max_retries": 1})),
                        mock.patch.object(llm, "_langfuse", None), mock.patch.object(llm, "_sleep", lambda _: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_prices_by_prefix_and_none_without_usage(self):
        self.assertEqual(llm.estimate_cost_usd("mistral-large-2512", {"prompt_tokens": 1_000_000, "completion_tokens": 0}),
                         {"input": 2.0, "output": 0.0, "total": 2.0})
        self.assertEqual(llm.estimate_cost_usd("mistral-small-latest", {"prompt_tokens": 0, "completion_tokens": 1_000_000})["total"], 0.3)
        self.assertEqual(llm.estimate_cost_usd("some-new-model", {"prompt_tokens": 1_000_000})["total"], 2.0)
        self.assertIsNone(llm.estimate_cost_usd("mistral-large", None))
        self.assertIn("estimate", llm.COST_SOURCE)

    def test_run_cost_sums_calls_and_logs_failed_attempts(self):
        client = NS(chat=NS(complete=mock.Mock(side_effect=[HTTPErr(503), chat_resp("mistral-large-x", 1000, 500)])))
        with mock.patch.object(llm, "_client", client), llm.run_trace("t", run_id="run-c") as ctx:
            llm.chat([{"role": "user", "content": "hi"}], name="one")
            cost = llm.run_cost()
        self.assertEqual([c["error"] is None for c in ctx.llm_calls], [False, True])
        self.assertEqual(cost["total_tokens"], 1500)
        self.assertAlmostEqual(cost["cost_usd"], 1000 / 1e6 * 2 + 500 / 1e6 * 6)
        self.assertEqual(llm.run_cost()["calls"], [])  # outside a run


if __name__ == "__main__":
    unittest.main()


class ChunkedAnswerTest(unittest.TestCase):
    """mistral-large-latest returns [ThinkChunk, TextChunk]: the answer is the text, not a JSON dump of the chunks."""

    def test_thinking_is_not_the_answer(self):
        think = NS(model_dump=lambda **k: {"type": "thinking", "thinking": [{"type": "text", "text": "hmm"}]})
        text = NS(model_dump=lambda **k: {"type": "text", "text": "ok"})
        resp = NS(choices=[NS(finish_reason="stop", message=NS(content=[think, text], tool_calls=None))])
        self.assertEqual(llm._parse_response("chat", resp)["text"], "ok")
        only_think = NS(choices=[NS(finish_reason="length", message=NS(content=[think], tool_calls=None))])
        self.assertIsNone(llm._parse_response("chat", only_think)["text"])
