import os
import unittest
from unittest import mock

from fenetre import config


class ConfigTest(unittest.TestCase):
    def test_defaults_and_masking(self):
        env = {"MISTRAL_API_KEY": "sk-secret-123", "LANGFUSE_SECRET_KEY": "lf-secret", "AGENT_MAX_STEPS": "5"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(config, "_load_dotenv"):
            s = config.get_settings(reload=True)
        self.assertEqual(s.agent_max_steps, 5)
        self.assertEqual(s.agent_max_replans, 2)
        self.assertEqual(s.model_critic, s.model_orchestrator)
        self.assertTrue(s.dry_run)
        self.assertFalse(s.langfuse_enabled)  # public key missing
        text = repr(s) + str(s.public())
        self.assertNotIn("sk-secret-123", text)
        self.assertNotIn("lf-secret", text)
        self.assertEqual(s.public()["mistral_api_key"], "<set>")

    def test_env_example_lists_every_env_var(self):
        src = open(config.__file__).read()
        import re
        used = set(re.findall(r'_(?:str|int|float)\("([A-Z_]+)"', src))
        example = open(config.REPO_ROOT / ".env.example").read()
        missing = [v for v in used if f"{v}=" not in example]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
