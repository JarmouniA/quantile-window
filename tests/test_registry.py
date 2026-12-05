"""registry tests: stored agent when allowed, inline agent when the org may not create agents. No network."""
import json
import tempfile
import unittest
from unittest import mock

from fenetre import llm
from fenetre.agents import registry

SPEC = dict(name="fenetre-x", model="m", instructions="be good", tools=[{"type": "function"}],
            completion_args={"temperature": 0.0}, description="d")


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def ensure(self, **kw):
        return registry.ensure_agent(**SPEC, cache_dir=self.tmp.name, **kw)

    def test_override_id_wins(self):
        self.assertEqual(self.ensure(override_id="ag-env").start_kwargs(), {"agent_id": "ag-env"})

    def test_stored_agent_is_created_once(self):
        with mock.patch.object(llm, "create_agent", return_value=mock.Mock(id="ag-1")) as ca:
            a, b = self.ensure(), self.ensure()
        self.assertEqual((a.start_kwargs(), b.start_kwargs(), ca.call_count), ({"agent_id": "ag-1"},) * 2 + (1,))

    def test_forbidden_creation_falls_back_to_an_inline_agent_once(self):
        err = llm.LLMError("403", status_code=403, retryable=False, attempts=1, error_type="SDKError")
        with mock.patch.object(llm, "create_agent", side_effect=err) as ca:
            a, b = self.ensure(), self.ensure()
        self.assertEqual(ca.call_count, 1)
        self.assertEqual(a.start_kwargs(), {"model": "m", "instructions": "be good", "tools": [{"type": "function"}],
                                            "completion_args": {"temperature": 0.0}})
        self.assertEqual(b.start_kwargs(), a.start_kwargs())
        cache = json.loads((__import__("pathlib").Path(self.tmp.name) / "agents.json").read_text())
        self.assertTrue(any(v.get("inline") for v in cache.values()))

    def test_other_errors_are_not_swallowed(self):
        err = llm.LLMError("401", status_code=401, retryable=False, attempts=1, error_type="SDKError")
        with mock.patch.object(llm, "create_agent", side_effect=err):
            with self.assertRaises(llm.LLMError):
                self.ensure()


if __name__ == "__main__":
    unittest.main()
