import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from prompt_toolkit.document import Document
from prompt_toolkit import PromptSession
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput

from ui.cli.input_handler import InputHandler, LazyFileHistory, SlashCommandCompleter


class TestInputHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.az_home = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @patch("ui.cli.input_handler.PromptSession")
    def test_initialize_uses_az_session_dir(self, prompt_session_mock):
        handler = InputHandler(self.az_home, session_id="session-1")

        handler.initialize()

        expected_dir = self.az_home / "sessions" / "session-1"
        self.assertEqual(handler.session_dir, expected_dir)
        self.assertEqual(handler.history_file, expected_dir / "az_history")
        prompt_session_mock.assert_called_once()
        self.assertFalse(expected_dir.exists())

    def test_history_creates_directory_only_when_input_is_stored(self):
        history_path = self.az_home / "sessions" / "session-1" / "az_history"
        history = LazyFileHistory(str(history_path))
        self.assertFalse(history_path.parent.exists())
        history.append_string("hello")
        self.assertTrue(history_path.exists())

    def test_slash_completer_lists_commands_for_a_slash_prefix(self):
        completions = list(
            SlashCommandCompleter().get_completions(Document("/"), None)
        )

        self.assertIn("/help", [completion.text for completion in completions])
        self.assertIn("/weather", [completion.text for completion in completions])

    def test_slash_completer_does_not_complete_normal_prompt_text(self):
        completions = list(
            SlashCommandCompleter().get_completions(Document("weather"), None)
        )

        self.assertEqual(completions, [])


class TestVoiceInput(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_enter_waits_until_input_is_idle(self):
        with create_pipe_input() as pipe, patch("ui.cli.input_handler.VOICE_ENTER_IDLE_SECONDS", 0.15):
            handler = InputHandler(Path("/tmp"), "test")
            handler.prompt_session = PromptSession(input=pipe, output=DummyOutput())
            task = asyncio.create_task(handler.read_voice_input())
            await asyncio.sleep(0.03)
            pipe.send_text("\r")
            await asyncio.sleep(0.1)
            self.assertFalse(task.done())
            pipe.send_text("\r")
            await asyncio.sleep(0.1)
            self.assertFalse(task.done())
            self.assertEqual(await asyncio.wait_for(task, 1), "")

    async def test_voice_command_is_submitted_without_delay(self):
        with create_pipe_input() as pipe, patch("ui.cli.input_handler.VOICE_ENTER_IDLE_SECONDS", 1):
            handler = InputHandler(Path("/tmp"), "test")
            handler.prompt_session = PromptSession(input=pipe, output=DummyOutput())
            task = asyncio.create_task(handler.read_voice_input())
            await asyncio.sleep(0.03)
            pipe.send_text("/text\r")
            self.assertEqual(await asyncio.wait_for(task, 0.5), "/text")


if __name__ == "__main__":
    unittest.main()
