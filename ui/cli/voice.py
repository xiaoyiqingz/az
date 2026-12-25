"""DeepSeek speech services and in-memory microphone/speaker audio."""

from __future__ import annotations

import asyncio
import io
import wave
from typing import Awaitable, Callable

import httpx

SAMPLE_RATE = 16000
MAX_SECONDS = 120
TTS_CHARS = 3000


def _audio_module():
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise RuntimeError("语音功能需要 sounddevice 和 PortAudio，请先安装项目依赖。") from exc
    return sounddevice


async def record_audio(wait_for_stop: Callable[[], Awaitable[bool]]) -> bytes | None:
    """Record mono PCM into memory until Enter or the API duration limit."""
    sounddevice = _audio_module()
    frames: list[bytes] = []
    byte_limit = SAMPLE_RATE * 2 * MAX_SECONDS
    size = 0
    loop = asyncio.get_running_loop()
    full = asyncio.Event()
    overflow = False

    def callback(indata, _frames, _time, status):
        nonlocal size, overflow
        if status.input_overflow:
            overflow = True
            loop.call_soon_threadsafe(full.set)
            return
        chunk = bytes(indata)[:byte_limit - size]
        if chunk:
            frames.append(chunk)
            size += len(chunk)
        if size >= byte_limit:
            loop.call_soon_threadsafe(full.set)

    with sounddevice.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=callback):
        stop_task = asyncio.create_task(wait_for_stop())
        full_task = asyncio.create_task(full.wait())
        try:
            done, _ = await asyncio.wait(
                (stop_task, full_task), timeout=MAX_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
            if stop_task in done:
                if not stop_task.result():
                    return None
            elif overflow:
                raise RuntimeError("麦克风输入溢出，录音已停止；请检查音频设备后重试。")
            else:
                print("\n录音已达到时长限制，正在处理已录制内容。")
        finally:
            for task in (stop_task, full_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stop_task, full_task, return_exceptions=True)

    if not frames:
        raise RuntimeError("没有录制到音频。请等一两秒再结束录音，并检查终端的麦克风权限。")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(b"".join(frames))
    return output.getvalue()


class DeepSeekVoice:
    def __init__(self, api_key: str | None):
        if not api_key:
            raise ValueError("请先配置 DEEPSEEK_API_KEY 才能使用语音模式。")
        self.api_key = api_key

    async def transcribe(self, audio: bytes) -> str:
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post(
                "https://api.deepseek.com/v1/tools/asr",
                headers={"Authorization": f"Bearer {self.api_key}"},
                files={"file": ("speech.wav", audio, "audio/wav")},
            )
            response.raise_for_status()
            text = response.json().get("text")
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("没有识别到文字，请重试。")
            return text.strip()

    async def speak(self, text: str) -> None:
        sounddevice = _audio_module()
        async with httpx.AsyncClient(timeout=120) as client:
            for start in range(0, len(text), TTS_CHARS):
                chunk = text[start:start + TTS_CHARS]
                if not chunk.strip():
                    continue
                response = await client.post(
                    "https://api.deepseek.com/v1/tools/tts",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"text": chunk, "format": "pcm", "filter_markdown": True},
                )
                response.raise_for_status()
                pcm = response.content
                if not pcm or len(pcm) % 2:
                    raise RuntimeError("语音合成返回的音频为空或不完整。")
                await _play_pcm(sounddevice, pcm)


async def _play_pcm(sounddevice, pcm: bytes) -> None:
    """Stop the audio stream promptly if the calling task is cancelled."""
    loop = asyncio.get_running_loop()
    finished = asyncio.Event()
    position = 0

    def callback(outdata, _frames, _time, _status):
        nonlocal position
        length = len(outdata)
        chunk = pcm[position:position + length]
        position += len(chunk)
        outdata[:] = chunk + bytes(length - len(chunk))
        if position >= len(pcm):
            raise sounddevice.CallbackStop

    def on_finished():
        loop.call_soon_threadsafe(finished.set)

    with sounddevice.RawOutputStream(
        samplerate=24000, channels=1, dtype="int16",
        callback=callback, finished_callback=on_finished,
    ) as stream:
        try:
            await finished.wait()
        except asyncio.CancelledError:
            stream.abort()
            raise
