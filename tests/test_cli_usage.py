import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage, RunUsage

from ui.cli.usage import SessionUsage


class TestSessionUsage(unittest.TestCase):
    def test_records_completed_turns_and_restores_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.json"
            tracker = SessionUsage(path, "session-1", False)
            priced = ModelResponse(
                parts=[TextPart("answer")], model_name="deepseek-chat",
                provider_name="deepseek",
                usage=RequestUsage(input_tokens=1000, output_tokens=100, cache_read_tokens=200),
            )
            unknown = ModelResponse(
                parts=[TextPart("answer")], model_name="unknown-test-model",
                usage=RequestUsage(input_tokens=20, output_tokens=5),
            )
            result = SimpleNamespace(
                usage=RunUsage(input_tokens=1020, output_tokens=105, cache_read_tokens=200, requests=2),
                new_messages=lambda: [priced, unknown],
            )
            tracker.record(result, "deepseek-chat")
            saved = json.loads(path.read_text())
            self.assertEqual(saved["session_id"], "session-1")
            self.assertEqual(saved["totals"]["input_tokens"], 1020)
            self.assertEqual(saved["totals"]["output_tokens"], 105)
            self.assertEqual(saved["totals"]["cache_read_tokens"], 200)
            self.assertEqual(saved["totals"]["unpriced_requests"], 1)
            self.assertGreater(Decimal(saved["totals"]["known_cost"]), 0)
            restored = SessionUsage(path, "session-1", True)
            self.assertIn("1 次请求费用未知", restored.display())
            self.assertNotIn("旧会话历史未计入", restored.display())
            restored.record(result, "deepseek-chat")
            self.assertEqual(restored.data["totals"]["input_tokens"], 2040)
            self.assertEqual(len(restored.data["turns"]), 2)

    def test_prior_history_and_interrupted_turns_are_marked_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            tracker = SessionUsage(Path(directory) / "usage.json", "session-1", True)
            tracker.mark_incomplete()
            restored = SessionUsage(tracker.path, "session-1", True)
            self.assertIn("旧会话历史未计入", restored.display())
            self.assertIn("中断或失败的对话未完整计入", restored.display())

    def test_cost_reported_by_response_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            tracker = SessionUsage(Path(directory) / "usage.json", "session-1", False)
            response = ModelResponse(parts=[], usage=RequestUsage(input_tokens=3, cost=Decimal("0.1")))
            tracker.record(SimpleNamespace(usage=RunUsage(input_tokens=3, requests=1), new_messages=lambda: [response]), "model")
            self.assertEqual(tracker.data["totals"]["known_cost"], "0.1")

    def test_real_agent_run_result_is_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            result = Agent(TestModel()).run_sync("hello")
            tracker = SessionUsage(Path(directory) / "usage.json", "session-1", False)
            tracker.record(result, "test")
            self.assertEqual(tracker.data["totals"]["input_tokens"], result.usage.input_tokens)
            self.assertEqual(tracker.data["totals"]["output_tokens"], result.usage.output_tokens)
            self.assertEqual(len(tracker.data["turns"]), 1)
