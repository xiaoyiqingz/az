"""AZ 的终端交互入口。"""

from __future__ import annotations

import asyncio
import signal

from rich.console import Console
from rich.panel import Panel

from config.settings import Settings
from commands.builtin_commands import CommandType, process_builtin_command
from core.server import (
    AgentSession,
    build_usage_limit_prompt,
    open_agent_session,
    stream_session_turn,
)
from core.shell_approval import ShellApprovalRequest
from core.stream_event_handler import consume_stream_events, render_message_history
from tools.register import get_tool_status_labels

from .input_handler import InputHandler
from .model_command import describe_model, handle_model_command, is_model_command
from .output_formatter import create_formatter
from .usage import SessionUsage
from .voice import DeepSeekVoice, record_audio


async def run_cli(
    settings: Settings,
    session_id: str,
    requested_project_path: str | None = None,
    resumed: bool = False,
) -> None:
    """Run the existing interactive CLI using the shared session service."""
    tool_status_labels = get_tool_status_labels()
    input_handler = InputHandler(settings.az_home, session_id=session_id)
    input_handler.initialize()

    # ``asyncio.run`` installs its own SIGINT handler before this coroutine
    # starts. Keep it for the idle case (where Ctrl-C still exits), but take
    # ownership while a turn is being streamed so Ctrl-C only cancels that turn.
    previous_sigint_handler = signal.getsignal(signal.SIGINT)
    active_turn: asyncio.Task | None = None
    turn_interrupted = False

    def handle_sigint(signum: int, frame: object) -> None:
        nonlocal turn_interrupted
        if active_turn is not None and not active_turn.done():
            turn_interrupted = True
            active_turn.cancel()
            return
        if callable(previous_sigint_handler):
            previous_sigint_handler(signum, frame)
            return
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handle_sigint)

    try:
        async with open_agent_session(
            settings=settings,
            session_id=session_id,
            requested_project_path=requested_project_path,
            defer_new_session=True,
        ) as session:
            usage = SessionUsage(
                settings.az_home / "sessions" / session_id / "usage.json",
                session_id,
                has_history=bool(session.all_messages),
            )
            _print_startup_panel(session, resumed)
            print(usage.display())

            # Some terminals render every Rich Live refresh on a new line, so keep
            # the existing stable final-Markdown behavior by default.
            formatter = create_formatter(use_live=False)
            voice: DeepSeekVoice | None = None

            if session.all_messages:
                formatter.print_status("正在恢复历史对话...")
                rendered_turns = render_message_history(session.all_messages, formatter)
                print(f"已展示 {rendered_turns} 条历史助手回复。")
                formatter.print_blank_line()

            try:
                while True:
                    try:
                        user_input = await (
                            input_handler.read_voice_input()
                            if voice is not None
                            else input_handler.read_input()
                        )
                        spoken_input = False
                        if voice is not None and not user_input.strip():
                            formatter.print_status("🎙️ 正在录音，请说话（最长 120 秒）")
                            audio = await record_audio(input_handler.wait_for_recording_stop)
                            if audio is None:
                                formatter.print_status("已取消录音。")
                                continue
                            try:
                                with Console().status("[bold cyan]正在识别语音…[/bold cyan]", spinner="dots"):
                                    user_input = await voice.transcribe(audio)
                                spoken_input = True
                            finally:
                                del audio
                        if not spoken_input and user_input.strip().lower() == "/voice":
                            voice = DeepSeekVoice(session.deps.settings.models.deepseek.api_key)
                            formatter.print_status("🎙️ 已进入语音模式 · 松开回车后稍等开始录音 · 输入 /text 返回文字模式")
                            continue
                        if not spoken_input and user_input.strip().lower() == "/text":
                            voice = None
                            formatter.print_status("⌨️ 已返回文字模式")
                            continue
                        if not user_input.strip():
                            continue
                        session.runtime.persist_pending_meta()
                        if not spoken_input and user_input.strip().lower() == "/usage":
                            print(usage.display())
                            continue
                        recovery_action = None if spoken_input else {
                            "/continue": "continue",
                            "/summarize": "summarize",
                        }.get(user_input.strip().lower())
                        if recovery_action is not None:
                            recovery = session.runtime.session_store.load_usage_limit_recovery()
                            if recovery is None:
                                print("当前没有可恢复的受限任务。")
                                continue
                            user_input = build_usage_limit_prompt(recovery, recovery_action)
                        if not spoken_input and is_model_command(user_input):
                            print(await handle_model_command(session, user_input))
                            input_handler.save_history()
                            continue
                        is_builtin, result, command_type = (False, None, None)
                        if not spoken_input:
                            is_builtin, result, command_type = process_builtin_command(
                                user_input, session_id=session_id
                            )
                        if is_builtin:
                            if command_type == CommandType.DIRECT:
                                if result is not None:
                                    print(result)
                                if user_input.strip().lower() in ("/exit", "/quit", "/q"):
                                    session.save_history()
                                    input_handler.save_history()
                                    break
                                continue
                            if command_type == CommandType.CONVERT:
                                user_input = result

                        formatter.print_user_input(user_input)
                        formatter.print_blank_line()
                        formatter.print_rule()
                        formatter.print_status("正在分析问题...")

                        turn_interrupted = False
                        active_turn = asyncio.create_task(
                            consume_stream_events(
                                stream=stream_session_turn(session, user_input),
                                formatter=formatter,
                                tool_status_labels=tool_status_labels,
                                on_shell_approval=lambda request: _confirm_shell_command(
                                    input_handler, session, request
                                ),
                            )
                        )
                        try:
                            stream_result = await active_turn
                        except asyncio.CancelledError:
                            if not turn_interrupted:
                                raise
                            # Do not persist partial model messages. The accepted user
                            # input remains in prompt history, while the next turn uses
                            # the last successfully persisted model-message history.
                            session.deps.shell_approvals.reject_all()
                            usage.mark_incomplete()
                            formatter.reset()
                            print("\n本轮回答已取消。\n")
                            input_handler.save_history()
                            continue
                        except Exception:
                            usage.mark_incomplete()
                            raise
                        finally:
                            active_turn = None

                        formatter.render_final()
                        formatter.reset()
                        if stream_result.usage_limit_reached is not None:
                            usage.mark_incomplete()
                            print("\n本轮达到分析预算。输入 /continue 继续分析，或 /summarize 生成阶段结论。\n")
                            input_handler.save_history()
                            continue
                        if stream_result.run_result is None:
                            raise RuntimeError("Agent 流式运行未返回最终结果")
                        usage.record(stream_result.run_result, session.active_model.model_name)
                        print(usage.display())
                        input_handler.save_history()
                        if voice is not None:
                            final_text = stream_result.run_result.output
                            if isinstance(final_text, str) and final_text.strip():
                                formatter.print_status("🔊 正在生成并播放语音…")
                                try:
                                    if not await _speak_until_cancelled(
                                        voice, final_text, input_handler
                                    ):
                                        print("已停止语音播放。")
                                except Exception as exc:
                                    print(f"语音播放失败，文字回答已保留：{exc}")
                        print()
                    except (KeyboardInterrupt, EOFError):
                        raise
                    except Exception as exc:
                        formatter.reset()
                        print(f"\n本轮处理失败，CLI 将继续运行：{exc}\n")
                        session.save_history()
                        input_handler.save_history()
            except (KeyboardInterrupt, EOFError, asyncio.CancelledError):
                session.save_history()
                input_handler.cleanup()
                raise
    finally:
        signal.signal(signal.SIGINT, previous_sigint_handler)


def _print_startup_panel(session: AgentSession, resumed: bool) -> None:
    """Render the startup context together so it is easy to scan in a terminal."""
    lines = [
        "请输入内容（生成时按 Ctrl-C 取消本轮；空闲时按 Ctrl-C 退出）",
        f"当前 session: {session.session_id}",
        f"当前项目目录: {session.project_path}",
        f"当前模型: {describe_model(session)}（/model 切换）",
        "输入 /voice 切换语音模式，/text 切回文字模式",
    ]
    if resumed:
        lines.append("已根据 --resume 加载该 session 的历史。")
    if session.ignored_requested_project_path:
        lines.append("已恢复 session 绑定的项目目录，忽略本次传入的 --project-path。")
    Console().print(
        Panel.fit(
            "\n".join(lines),
            title="[bold cyan]欢迎使用 AZ[/bold cyan]",
            border_style="cyan",
            padding=(0, 1),
        )
    )


async def _speak_until_cancelled(
    voice: DeepSeekVoice, text: str, input_handler: InputHandler
) -> bool:
    """Allow cancellation throughout synthesis and playback."""
    speech = asyncio.create_task(voice.speak(text))
    cancel_key = asyncio.create_task(input_handler.wait_for_voice_cancel())
    try:
        done, _ = await asyncio.wait((speech, cancel_key), return_when=asyncio.FIRST_COMPLETED)
        if speech in done:
            await speech
            return True
        await cancel_key
        return False
    finally:
        for task in (speech, cancel_key):
            if not task.done():
                task.cancel()
        await asyncio.gather(speech, cancel_key, return_exceptions=True)


async def _confirm_shell_command(
    input_handler: InputHandler,
    session: AgentSession,
    request: ShellApprovalRequest,
) -> None:
    try:
        approved = await input_handler.confirm_shell_command(
            request.command,
            request.working_directory,
            request.is_background,
        )
    except asyncio.CancelledError:
        session.deps.shell_approvals.resolve(request.approval_id, False)
        raise
    else:
        session.deps.shell_approvals.resolve(request.approval_id, approved)
