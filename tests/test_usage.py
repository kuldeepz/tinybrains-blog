import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "usage"))
import usage_log  # noqa: E402


class Usage(types.SimpleNamespace):
    pass


def resp(model="x:free", p=10, c=5, cost=0.0):
    u = Usage(prompt_tokens=p, completion_tokens=c, completion_tokens_details=Usage(reasoning_tokens=2),
              prompt_tokens_details=Usage(cached_tokens=1), model_extra={"cost": cost})
    return Usage(usage=u, model=model)


class UsageLog(unittest.TestCase):
    def setUp(self):
        self.f = Path(tempfile.mkdtemp()) / "u.jsonl"
        os.environ["TB_USAGE_FILE"] = str(self.f)
        os.environ["TB_USAGE_SOURCE"] = "blog"
        os.environ["GEMINI_POOL"] = json.dumps([{"name": "r1", "endpoint": "https://a.example.com/x", "key": "K1", "deployment": "D1"},
                                                {"name": "r2", "endpoint": "https://b.example.com", "key": "K2", "deployment": "D2"}])

    def rows(self):
        return [json.loads(x) for x in self.f.read_text().splitlines()]

    def test_azure_named_by_pool_and_no_secrets(self):
        usage_log.write(usage_log.from_response("b.example.com", resp("gpt-secret-deploy")))
        r = self.rows()[0]
        self.assertEqual((r["provider"], r["resource"], r["model"]), ("azure", "r2", "azure"))
        self.assertEqual((r["prompt"], r["completion"], r["reasoning"], r["cached"]), (10, 5, 2, 1))
        text = self.f.read_text()
        for bad in ("K1", "K2", "D1", "D2", "b.example.com", "gpt-secret-deploy"):
            self.assertNotIn(bad, text)

    def test_openrouter_keeps_public_model_and_cost(self):
        usage_log.write(usage_log.from_response("openrouter.ai", resp("meta/llama:free", cost=0.002)))
        r = self.rows()[0]
        self.assertEqual((r["provider"], r["model"], r["usd"]), ("openrouter", "meta/llama:free", 0.002))

    def test_video_row(self):
        usage_log.record_video("heygen/heygen-video-1", 10.21, 0.18)
        r = self.rows()[0]
        self.assertEqual((r["kind"], r["seconds"], r["usd"]), ("video", 10.21, 0.18))

    def test_wrapped_call_records_ok_and_failure(self):
        class Client:
            base_url = types.SimpleNamespace(host="a.example.com")

        class C:
            _client = Client()
            def create(self, **kw):
                if kw.get("boom"):
                    raise RuntimeError("x")
                return resp()
        w = usage_log._wrap(C.create)
        w(C())
        with self.assertRaises(RuntimeError):
            w(C(), boom=True)
        ok, bad = self.rows()
        self.assertTrue(ok["ok"] and ok["resource"] == "r1")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["err"], "RuntimeError")

    def test_off_outside_actions(self):
        del os.environ["TB_USAGE_FILE"]
        os.environ.pop("GITHUB_ACTIONS", None)
        self.assertFalse(usage_log.enabled())


if __name__ == "__main__":
    unittest.main()
