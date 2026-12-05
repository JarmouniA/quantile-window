"""llm.py tests with a fake Mistral client and a fake Langfuse. No network."""
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest import mock

from fenetre import config, llm


class HTTPErr(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


class ReadTimeout(Exception):
    pass


def chat_resp(text="ok"):
    return NS(model="mistral-large-test", usage=NS(model_dump=lambda **k: {"prompt_tokens": 11, "completion_tokens": 3,
                                                                            "total_tokens": 14}),
              choices=[NS(finish_reason="stop", message=NS(content=text, tool_calls=None))],
              model_dump=lambda **k: {"model": "mistral-large-test", "text": text})


class FakeClient:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0
        self.chat = NS(complete=self._complete)

    def _complete(self, **kw):
        self.calls += 1
        o = self.outcomes.pop(0)
        if isinstance(o, BaseException):
            raise o
        return o


class FakeLangfuse:
    def __init__(self):
        self.obs = []
        self.scores = []

    @contextmanager
    def start_as_current_observation(self, **kw):
        rec = {"start": kw, "updates": []}
        self.obs.append(rec)
        yield NS(update=lambda **u: rec["updates"].append(u), id=str(len(self.obs)))

    def get_current_trace_id(self):
        return "trace-123"

    def get_trace_url(self, trace_id=None):
        return f"https://lf.example/trace/{trace_id}"

    def create_score(self, **kw):
        self.scores.append(kw)

    def flush(self):
        pass


class LLMTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = {"EXPERIMENTS_DIR": self.tmp.name, "LLM_MAX_RETRIES": "3", "MISTRAL_API_KEY": "sk-SECRET-xyz",
               "LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "lf-SECRET"}
        self.envp = mock.patch.dict(os.environ, env, clear=True)
        self.envp.start()
        mock.patch.object(config, "_load_dotenv").start()
        config.get_settings(reload=True)
        self.lf = FakeLangfuse()
        self.sleeps = []
        mock.patch.object(llm, "_langfuse", self.lf).start()
        mock.patch.object(llm, "_sleep", self.sleeps.append).start()

    def tearDown(self):
        mock.patch.stopall()
        self.envp.stop()
        config.get_settings(reload=True)
        self.tmp.cleanup()

    def lines(self):
        out = []
        for f in sorted(os.listdir(self.tmp.name)):
            with open(os.path.join(self.tmp.name, f)) as fh:
                out += [json.loads(x) for x in fh]
        return out

    def gens(self):
        return [o for o in self.lf.obs if o["start"].get("as_type") == "generation"]

    def run_chat(self, outcomes):
        client = FakeClient(outcomes)
        with mock.patch.object(llm, "_client", client):
            with llm.run_trace("t", run_id="run-1", experiment="test-llm") as t:
                try:
                    return client, t, llm.chat([{"role": "system", "content": "sys"},
                                                {"role": "user", "content": "hi"}], name="smoke"), None
                except llm.LLMError as e:
                    return client, t, None, e

    def test_success_is_traced_and_logged(self):
        client, t, r, e = self.run_chat([chat_resp("hello")])
        self.assertIsNone(e)
        self.assertEqual((r.text, r.stop_reason, r.attempts), ("hello", "stop", 1))
        self.assertEqual(r.usage, {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14})
        self.assertEqual(t.trace_url, "https://lf.example/trace/trace-123")
        g = self.gens()
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["start"]["model_parameters"]["temperature"], 0.0)
        self.assertEqual(g[0]["updates"][0]["usage_details"], {"input": 11, "output": 3, "total": 14})
        (line,) = self.lines()
        for k in ("ts", "experiment", "run", "call", "model", "params", "system", "input", "output",
                  "stop_reason", "usage", "latency_ms", "error", "notes"):
            self.assertIn(k, line)
        self.assertEqual((line["system"], line["run"], line["trace_id"]), ("sys", "run-1", "trace-123"))

    def test_retries_429_5xx_timeout_then_succeeds(self):
        client, _, r, e = self.run_chat([HTTPErr(429), HTTPErr(503), ReadTimeout("slow"), chat_resp()])
        self.assertIsNone(e)
        self.assertEqual((client.calls, r.attempts, len(self.sleeps)), (4, 4, 3))
        self.assertEqual(len(self.gens()), 4)  # every attempt is a generation
        self.assertEqual([g["updates"][0].get("level") for g in self.gens()], ["ERROR"] * 3 + [None])
        ls = self.lines()
        self.assertEqual([l["attempt"] for l in ls], [1, 2, 3, 4])
        self.assertEqual([l["error"]["status_code"] if l["error"] else None for l in ls], [429, 503, None, None])
        self.assertIn("timeout", ls[2]["notes"])

    def test_gives_up_after_cap(self):
        client, _, r, e = self.run_chat([HTTPErr(500)] * 4)
        self.assertIsNotNone(e)
        self.assertEqual((client.calls, e.attempts, e.status_code), (4, 4, 500))
        self.assertEqual(self.lines()[-1]["notes"], "giving up")

    def test_never_retries_auth_or_bad_request(self):
        for status in (400, 401, 403, 422):
            with self.subTest(status=status):
                client, _, r, e = self.run_chat([HTTPErr(status), chat_resp()])
                self.assertEqual((client.calls, e.status_code, e.retryable), (1, status, False))
        self.assertEqual(self.sleeps, [])

    def test_keys_never_logged(self):
        self.run_chat([HTTPErr(429), chat_resp()])
        blob = json.dumps(self.lines()) + json.dumps(self.lf.obs, default=repr)
        self.assertNotIn("sk-SECRET-xyz", blob)
        self.assertNotIn("lf-SECRET", blob)

    def test_conversation_tool_calls_parsed(self):
        resp = NS(conversation_id="conv-1", usage=None,
                  outputs=[NS(type="function.call", tool_call_id="tc1", name="forecast",
                              arguments={"region": "bretagne"}, model="m-large")],
                  model_dump=lambda **k: {"conversation_id": "conv-1"})
        client = NS(beta=NS(conversations=NS(start=lambda **kw: resp)))
        with mock.patch.object(llm, "_client", client):
            r = llm.conversation_start(agent_id="ag-1", inputs="go", name="orchestrator.step1")
        self.assertEqual(r.tool_calls, [{"id": "tc1", "name": "forecast", "arguments": '{"region": "bretagne"}'}])
        self.assertEqual((r.stop_reason, r.conversation_id, r.model), ("derived:function_call", "conv-1", "m-large"))

    def test_inline_agent_conversation_sends_model_instructions_tools(self):
        seen = {}
        resp = NS(conversation_id="conv-2", usage=None, outputs=[NS(type="message.output", content="ok", model="m")],
                  model_dump=lambda **k: {"conversation_id": "conv-2"})
        client = NS(beta=NS(conversations=NS(start=lambda **kw: seen.update(kw) or resp)))
        with mock.patch.object(llm, "_client", client):
            r = llm.conversation_start(model="m", instructions="sys", tools=[{"type": "function"}],
                                       completion_args={"temperature": 0.0}, inputs="go", name="inline")
        self.assertEqual((seen["model"], seen["instructions"], seen["tools"]), ("m", "sys", [{"type": "function"}]))
        self.assertNotIn("agent_id", seen)
        self.assertEqual(r.text, "ok")

    def test_langfuse_disabled_is_loud(self):
        with mock.patch.dict(os.environ, {"LANGFUSE_PUBLIC_KEY": ""}), mock.patch.object(llm, "_langfuse", None), \
                mock.patch.object(llm, "_warned_no_langfuse", False), mock.patch("sys.stderr") as err:
            config.get_settings(reload=True)
            with mock.patch.object(llm, "_client", FakeClient([chat_resp()])):
                llm.chat([{"role": "user", "content": "x"}], name="n")
        self.assertIn("LANGFUSE DISABLED", "".join(c.args[0] for c in err.write.call_args_list))
        self.assertFalse(self.lines()[-1]["langfuse"])


class NoSDKOutsideLLM(unittest.TestCase):
    def test_grep(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run(["grep", "-rnE", r"Mistral\(|import mistralai|from mistralai", "fenetre"],
                             cwd=root, capture_output=True, text=True).stdout
        offenders = [l for l in out.splitlines() if not l.startswith("fenetre/llm.py")]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
