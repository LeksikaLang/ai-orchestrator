"""Optional offline Telegram voice-note transcription using faster-whisper."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
from threading import Lock

MAX_VOICE_BYTES = 19 * 1024 * 1024
MAX_VOICE_SECONDS = 300

_MODEL = None
_MODEL_LOCK = Lock()
_TRANSCRIBE_LOCK = Lock()


def validate_voice_payload(audio: bytes) -> None:
    if not isinstance(audio, bytes) or not audio:
        raise ValueError("Голосовое сообщение пустое.")
    if len(audio) > MAX_VOICE_BYTES:
        raise ValueError("Файл слишком большой: Telegram Bot API позволяет скачать до 20 МБ.")


def _load_model():
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None:
            return _MODEL
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "Локальный Whisper ещё не установлен. Выполни один раз: "
                "python -m pip install -r requirements-voice.txt"
            ) from exc

        model_name = os.getenv("VOICE_MODEL", "base").strip() or "base"
        cache_dir = Path(
            os.getenv("VOICE_MODEL_CACHE_DIR")
            or (Path.home() / ".cache" / "ai-orchestrator" / "whisper")
        ).expanduser()
        cache_dir.mkdir(parents=True, exist_ok=True)
        cpu_threads = max(1, min(int(os.getenv("VOICE_CPU_THREADS", "4")), 16))
        _MODEL = WhisperModel(
            model_name,
            device="cpu",
            compute_type="int8",
            cpu_threads=cpu_threads,
            num_workers=1,
            download_root=str(cache_dir),
        )
        return _MODEL


def transcribe_voice_bytes(audio: bytes) -> str:
    """Transcribe OGG/Opus bytes locally; downloads the model once on first use."""
    validate_voice_payload(audio)
    model = _load_model()

    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as handle:
        temp_path = Path(handle.name)
        handle.write(audio)

    try:
        # CTranslate2 model inference is serialized so concurrent voice notes
        # do not contend for the same CPU model instance.
        with _TRANSCRIBE_LOCK:
            segments, _info = model.transcribe(
                str(temp_path),
                beam_size=3,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            text = " ".join(segment.text.strip() for segment in segments if segment.text.strip())
        text = " ".join(text.split())
        if not text:
            raise ValueError("Не удалось распознать речь. Попробуй наговорить чуть чётче.")
        if len(text) > 9000:
            text = text[:9000].rsplit(" ", 1)[0].strip()
        return text
    finally:
        temp_path.unlink(missing_ok=True)
