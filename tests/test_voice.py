import asyncio
import io
import json
import unittest
import wave
from unittest.mock import patch

import httpx

from ui.cli import voice


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelling_playback_aborts_stream(self):
        started = asyncio.Event()
        events = []

        class OutputStream:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                started.set()
                return self

            def __exit__(self, *_args):
                events.append("closed")

            def abort(self):
                events.append("aborted")

        class Device:
            RawOutputStream = OutputStream

        task = asyncio.create_task(voice._play_pcm(Device, b"\x00\x00"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(events, ["aborted", "closed"])

    async def test_recording_builds_wav_in_memory(self):
        class InputStream:
            def __init__(self, **kwargs):
                self.callback = kwargs["callback"]

            def __enter__(self):
                self.callback(b"\x01\x00\x02\x00", 2, None, type("Status", (), {"input_overflow": False})())
                return self

            def __exit__(self, *_args):
                pass

        class Device:
            RawInputStream = InputStream

        async def stop():
            return True

        with patch.object(voice, "_audio_module", return_value=Device):
            audio = await voice.record_audio(stop)
        with wave.open(io.BytesIO(audio), "rb") as wav:
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.readframes(2), b"\x01\x00\x02\x00")

    async def test_cancelled_recording_does_not_return_audio(self):
        class InputStream:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

        class Device:
            RawInputStream = InputStream

        async def cancel():
            return False

        with patch.object(voice, "_audio_module", return_value=Device):
            self.assertIsNone(await voice.record_audio(cancel))

    async def test_deepseek_speech_requests_and_playback(self):
        requests = []
        played = []

        def handle(request):
            requests.append(request)
            if request.url.path.endswith("/asr"):
                self.assertIn(b"audio-data", request.content)
                return httpx.Response(200, json={"text": "你好"})
            self.assertEqual(json.loads(request.content)["text"], "回答")
            return httpx.Response(200, content=b"\x01\x00")

        class OutputStream:
            def __init__(self, **kwargs):
                self.options = kwargs

            def __enter__(self):
                out = bytearray(2)
                try:
                    self.options["callback"](out, 1, None, None)
                except Device.CallbackStop:
                    pass
                played.append((self.options, bytes(out)))
                self.options["finished_callback"]()
                return self

            def __exit__(self, *_args):
                pass

        class Device:
            RawOutputStream = OutputStream
            class CallbackStop(Exception):
                pass

        original_client = httpx.AsyncClient
        def client(**kwargs):
            return original_client(transport=httpx.MockTransport(handle), **kwargs)

        with patch.object(voice.httpx, "AsyncClient", side_effect=client), patch.object(voice, "_audio_module", return_value=Device):
            service = voice.DeepSeekVoice("test-key")
            self.assertEqual(await service.transcribe(b"audio-data"), "你好")
            await service.speak("回答")

        self.assertEqual([r.url.path for r in requests], ["/v1/tools/asr", "/v1/tools/tts"])
        self.assertEqual(played[0][0]["samplerate"], 24000)
        self.assertEqual(played[0][1], b"\x01\x00")

    async def test_empty_transcript_is_rejected(self):
        original_client = httpx.AsyncClient
        with patch.object(voice.httpx, "AsyncClient", side_effect=lambda **kw: original_client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"text": " "})), **kw)):
            with self.assertRaisesRegex(RuntimeError, "没有识别到文字"):
                await voice.DeepSeekVoice("key").transcribe(b"audio")

    def test_api_key_required(self):
        with self.assertRaisesRegex(ValueError, "DEEPSEEK_API_KEY"):
            voice.DeepSeekVoice("")
