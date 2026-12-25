import asyncio
import signal
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from commands.builtin_commands import CommandType
from config.settings import load_settings
from core.shell_approval import ShellApprovalManager
from ui.cli import runner


class _InputHandler:
    def __init__(self, *_args, **_kwargs):
        self.inputs = iter(("explain this", "/exit"))
        self.save_history = MagicMock()
        self.cleanup = MagicMock()

    def initialize(self):
        pass

    async def read_input(self):
        return next(self.inputs)

    async def read_voice_input(self):
        return next(self.inputs)

    async def wait_for_recording_stop(self):
        return True

    async def wait_for_voice_cancel(self):
        await asyncio.Event().wait()


class TestCliRunner(unittest.IsolatedAsyncioTestCase):
    async def test_voice_playback_can_be_cancelled(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        class Voice:
            async def speak(self, _text):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

        class Input:
            async def wait_for_voice_cancel(self):
                await started.wait()

        self.assertFalse(await runner._speak_until_cancelled(Voice(), "hello", Input()))
        self.assertTrue(stopped.is_set())

    async def test_voice_mode_passes_transcript_to_existing_agent_and_speaks_final_output(self):
        input_handler = _InputHandler()
        input_handler.inputs = iter(("/voice", "", "/text", "/exit"))
        settings = load_settings({"DEEPSEEK_API_KEY": "test-key", "AZ_HOME": "/tmp/az-tests"})
        session = SimpleNamespace(
            session_id="session-1", project_path=Path("/workspace"),
            ignored_requested_project_path=False, all_messages=[],
            runtime=SimpleNamespace(persist_pending_meta=MagicMock()),
            deps=SimpleNamespace(settings=settings, shell_approvals=ShellApprovalManager("session-1")),
            active_model=SimpleNamespace(model_name="deepseek-chat"), save_history=MagicMock(),
        )

        @asynccontextmanager
        async def open_session(**_kwargs):
            yield session

        class Voice:
            def __init__(self, key):
                self.key = key
                self.spoken = []

            async def transcribe(self, audio):
                self.audio = audio
                return "识别的文字"

            async def speak(self, text):
                self.spoken.append(text)

        service = Voice("test-key")
        async def record(stop):
            await stop()
            return b"recording"

        result = SimpleNamespace(output="最终回答")
        async def consume(**_kwargs):
            return SimpleNamespace(run_result=result, usage_limit_reached=None)

        stream = MagicMock(return_value=object())
        usage = MagicMock()
        with (
            patch.object(runner, "InputHandler", return_value=input_handler),
            patch.object(runner, "open_agent_session", open_session),
            patch.object(runner, "DeepSeekVoice", return_value=service),
            patch.object(runner, "record_audio", record),
            patch.object(runner, "stream_session_turn", stream),
            patch.object(runner, "consume_stream_events", consume),
            patch.object(runner, "SessionUsage", return_value=usage),
            patch.object(runner, "create_formatter", return_value=MagicMock()),
            patch.object(runner, "get_tool_status_labels", return_value={}),
        ):
            await runner.run_cli(settings, "session-1")
        stream.assert_called_once_with(session, "识别的文字")
        self.assertEqual(service.spoken, ["最终回答"])
        self.assertEqual(service.audio, b"recording")

    async def test_ctrl_c_cancels_active_turn_and_returns_to_input(self):
        input_handler = _InputHandler()
        formatter = MagicMock()
        session = SimpleNamespace(
            session_id="session-1",
            project_path=Path("/workspace"),
            ignored_requested_project_path=False,
            all_messages=[],
            runtime=SimpleNamespace(persist_pending_meta=MagicMock()),
            deps=SimpleNamespace(
                shell_approvals=ShellApprovalManager("session-1"),
                settings=load_settings({}),
            ),
            active_model=SimpleNamespace(model_name="deepseek-chat"),
            save_history=MagicMock(),
        )
        turn_started = asyncio.Event()
        registered_handlers = []

        @asynccontextmanager
        async def open_session(**_kwargs):
            yield session

        async def consume_until_cancelled(**_kwargs):
            turn_started.set()
            await asyncio.Event().wait()

        def builtin_command(value, **_kwargs):
            if value == "/exit":
                return True, "", CommandType.DIRECT
            return False, None, None

        def record_signal_handler(_signal_number, handler):
            registered_handlers.append(handler)

        def old_sigint_handler(_signum, _frame):
            raise KeyboardInterrupt

        settings = SimpleNamespace(az_home=Path("/tmp/az-tests"))
        with (
            patch.object(runner, "InputHandler", return_value=input_handler),
            patch.object(runner, "open_agent_session", open_session),
            patch.object(runner, "consume_stream_events", consume_until_cancelled),
            patch.object(runner, "create_formatter", return_value=formatter),
            patch.object(runner, "get_tool_status_labels", return_value={}),
            patch.object(runner, "process_builtin_command", side_effect=builtin_command),
            patch.object(runner.signal, "getsignal", return_value=old_sigint_handler),
            patch.object(runner.signal, "signal", side_effect=record_signal_handler),
        ):
            cli_task = asyncio.create_task(runner.run_cli(settings, "session-1"))
            await turn_started.wait()
            registered_handlers[0](signal.SIGINT, None)
            await cli_task

        formatter.reset.assert_called()
        input_handler.save_history.assert_called()
        session.save_history.assert_called_once()
        self.assertIs(registered_handlers[-1], old_sigint_handler)

    async def test_cancelled_shell_confirmation_rejects_request(self):
        manager = ShellApprovalManager("session-1")
        request = manager.create_request(
            command="make test", working_directory="/workspace", is_background=False
        )
        session = SimpleNamespace(deps=SimpleNamespace(shell_approvals=manager))
        confirmation_started = asyncio.Event()

        class BlockingInput:
            async def confirm_shell_command(self, *_args):
                confirmation_started.set()
                await asyncio.Event().wait()

        decision = asyncio.create_task(manager.wait_for_decision(request.approval_id))
        confirmation = asyncio.create_task(
            runner._confirm_shell_command(BlockingInput(), session, request)
        )
        await confirmation_started.wait()
        confirmation.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await confirmation
        self.assertFalse(await decision)
