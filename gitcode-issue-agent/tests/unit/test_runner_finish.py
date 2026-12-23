import contextlib
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from sandbox.runner import Result, run_with_structured_finish


class StructuredFinishTest(unittest.TestCase):
    def setUp(self):
        self.conv = Mock()
        self.conv.state.events = []
        self.finish = Mock()
        self.agent = SimpleNamespace(tools_map={"finish": self.finish})
        self.log = io.StringIO()

    def invoke(self, mode):
        with contextlib.redirect_stdout(self.log):
            return run_with_structured_finish(self.conv, self.agent, mode, "original prompt")

    def test_valid_finish_needs_no_retry(self):
        self.finish.parse_last_response.return_value = Result(outcome="answer", reply="reply")
        result = self.invoke("consult")
        self.assertEqual(result.outcome, "answer")
        self.assertEqual(self.conv.run.call_count, 1)
        self.assertIn("finish", self.conv.send_message.call_args.args[0])
        self.assertIn("FINISH_OK attempt=1", self.log.getvalue())

    def test_missing_finish_recovers_in_same_conversation(self):
        self.finish.parse_last_response.side_effect = [
            None, Result(outcome="answer", reply="分析完成")
        ]
        result = self.invoke("consult")
        self.assertEqual(result.reply, "分析完成")
        self.assertEqual(self.conv.run.call_count, 2)
        self.assertIn("上一轮", self.conv.send_message.call_args.args[0])
        self.assertIn("missing_finish_result", self.log.getvalue())
        self.assertIn("FINISH_OK attempt=2", self.log.getvalue())

    def test_incorrect_mode_or_empty_fields_retried(self):
        self.finish.parse_last_response.side_effect = [
            Result(outcome="implemented", reply="wrong mode"),
            Result(outcome="plan", reply="missing plan"),
            Result(outcome="clarify", reply="请补充复现步骤"),
        ]
        self.assertEqual(self.invoke("plan").outcome, "clarify")
        self.assertEqual(self.conv.run.call_count, 3)

    def test_invalid_schema_retried_without_echoing_model_content(self):
        self.finish.parse_last_response.side_effect = [
            ValueError("untrusted model output"), {"outcome":"answer", "reply":"valid"}
        ]
        self.assertEqual(self.invoke("consult").reply, "valid")
        self.assertIn("invalid_finish_schema", self.log.getvalue())
        self.assertNotIn("untrusted model output", self.log.getvalue())

    def test_fix_never_promotes_unstructured_or_wrong_mode_result(self):
        self.finish.parse_last_response.side_effect = [
            None, Result(outcome="answer", reply="done"), None
        ]
        with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
            self.invoke("fix")
        self.assertEqual(self.conv.run.call_count, 3)

    def test_empty_reply_not_accepted(self):
        self.finish.parse_last_response.side_effect = [
            Result(outcome="answer", reply="  "),
            Result(outcome="answer", reply="valid"),
        ]
        self.assertEqual(self.invoke("consult").reply, "valid")
        self.assertEqual(self.conv.run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
