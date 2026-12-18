"""Verify live media providers with generated, non-sensitive fixtures.

Run from apps/backend with its configured .env and Windows speech/FFmpeg tools.
This command sends only synthetic fixture content to Gemini and Groq and never
reads or writes application database records.
"""

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont

FIXTURE_LINES = [
    "CORTEX MEDIA VERIFICATION",
    "Project Atlas uses Python.",
    "The launch date is April 15.",
    "pip install fastapi",
    "PORT=8123",
]
NARRATION = (
    "Project Atlas uses Python. The launch date is April fifteenth. "
    "The server port is eight one two three."
)


class ProviderLog(logging.Handler):
    """Retain status codes without emitting request URLs or credentials."""

    def __init__(self):
        super().__init__()
        self.statuses = set()

    def emit(self, record):
        self.statuses.update(re.findall(r"\b[45]\d\d\b", record.getMessage()))


def assert_facts(text, *facts):
    normalized = re.sub(r"\s+", " ", text.lower())
    missing = [fact for fact in facts if fact.lower() not in normalized]
    if missing:
        raise AssertionError("Missing synthetic fixture facts: " + ", ".join(missing))


def main():
    load_dotenv(Path(__file__).with_name(".env"))
    os.environ["WHISPER_PROVIDER"] = "groq"
    log = ProviderLog()
    root = logging.getLogger()
    root.handlers = [log]
    root.setLevel(logging.WARNING)
    results = []

    def check(name, action, provider="local"):
        started = time.monotonic()
        log.statuses.clear()
        try:
            action()
            result = {"stage": name, "status": "PASS", "provider": provider}
        except Exception as exc:
            result = {
                "stage": name,
                "status": "FAIL",
                "provider": provider,
                "error_type": type(exc).__name__,
            }
            code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            if code:
                result["provider_status"] = str(code)
            elif log.statuses:
                result["provider_status"] = sorted(log.statuses)
            if isinstance(exc, AssertionError):
                result["assertion"] = str(exc)
        result["seconds"] = round(time.monotonic() - started, 2)
        results.append(result)
        print(json.dumps(result), flush=True)
        return result["status"] == "PASS"

    with tempfile.TemporaryDirectory(prefix="cortex_live_media_") as temp:
        folder = Path(temp)
        image_path = folder / "fixture.png"
        narration_path = folder / "narration.wav"
        video_path = folder / "fixture.mp4"
        audio_path = folder / "extracted.wav"

        def create_image():
            font = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 42)
            with Image.new("RGB", (1280, 720), "white") as image:
                draw = ImageDraw.Draw(image)
                for i, line in enumerate(FIXTURE_LINES):
                    draw.text((65, 80 + i * 100), line, fill="black", font=font)
                image.save(image_path)

        def create_narration():
            speech = (
                "Add-Type -AssemblyName System.Speech; "
                "$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "try { $speaker.Rate = -1; "
                "$speaker.SetOutputToWaveFile($env:WAVPATH); "
                "$speaker.Speak($env:SPEECH_TEXT) } finally { $speaker.Dispose() }"
            )
            environment = {
                **os.environ,
                "WAVPATH": str(narration_path),
                "SPEECH_TEXT": NARRATION,
            }
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", speech],
                env=environment,
                check=True,
                capture_output=True,
                timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            assert narration_path.stat().st_size > 1000

        def create_video():
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-loop",
                    "1",
                    "-i",
                    str(image_path),
                    "-i",
                    str(narration_path),
                    "-c:v",
                    "libx264",
                    "-tune",
                    "stillimage",
                    "-pix_fmt",
                    "yuv420p",
                    "-r",
                    "10",
                    "-c:a",
                    "aac",
                    "-shortest",
                    str(video_path),
                ],
                check=True,
                capture_output=True,
                timeout=60,
            )
            assert video_path.stat().st_size > 1000

        image_ok = check("create_image", create_image)
        narration_ok = check("create_narration", create_narration)
        video_ok = image_ok and narration_ok and check("create_video", create_video)

        def image_ocr():
            from services.processors.image_processor import ImageProcessor

            assert_facts(
                ImageProcessor().process(str(image_path)),
                "atlas",
                "python",
                "fastapi",
                "8123",
            )

        def video_ocr():
            from services.processors.video_processor import process_video_frames

            text = process_video_frames(str(video_path), str(folder / "frames"))
            assert_facts(text, "atlas", "python", "fastapi", "8123")

        def audio_extract():
            from services.processors.audio_processor import extract_audio

            extract_audio(str(video_path), str(audio_path))
            assert audio_path.stat().st_size > 1000

        def transcribe():
            from services.transcription_service import TranscriptionService

            service = TranscriptionService()
            assert service.provider == "groq"
            assert_facts(
                service.transcribe(str(audio_path)), "atlas", "python", "april"
            )

        if image_ok:
            check("image_ocr", image_ocr, "Gemini/Tesseract")
        if video_ok:
            check("video_frame_ocr", video_ocr, "Gemini")
            if check("audio_extract", audio_extract):
                check("audio_transcription", transcribe, "Groq whisper-large-v3")

    passed = len(results) == 7 and all(item["status"] == "PASS" for item in results)
    print(
        json.dumps(
            {
                "result": "PASS" if passed else "FAIL",
                "passed": sum(item["status"] == "PASS" for item in results),
                "total": len(results),
                "temporary_fixtures_removed": True,
            }
        ),
        flush=True,
    )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
