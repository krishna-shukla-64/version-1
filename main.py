"""EDITH v1.0 web server: HTTP routing, PIN auth and service wiring."""

import base64
import hmac
import logging
import math
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ai.llm_client import LLMClient, LLMError
from config import get_settings
from conversation.context import ConversationContext, StorageError
from conversation.controller import ConversationController
from voice.stt import SpeechToText, STTError
from voice.tts import TextToSpeech

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("edith")

STATIC_DIR = Path(__file__).resolve().parent / "static"
# One byte limit shared with the speech module: larger uploads are never fully read.
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
AUDIO_MIME_TYPE = "audio/mpeg"

try:
    settings = get_settings()
    context = ConversationContext(
        settings.DATABASE_PATH,
        settings.MAX_CONTEXT_MESSAGES,
        turso_url=settings.TURSO_DATABASE_URL,
        turso_token=settings.TURSO_AUTH_TOKEN,
    )
    llm_client = LLMClient(settings)
    controller = ConversationController(settings, llm_client, context)
    stt = SpeechToText(settings)
    tts = TextToSpeech(settings)
except Exception as exc:
    # Settings errors hide input values, so no secrets are printed here.
    logger.error("EDITH could not start: %s", exc)
    raise SystemExit(1) from None

logger.info("Chat history is stored in the %s.", context.storage_name)
if not settings.GROQ_API_KEY:
    logger.warning("GROQ_API_KEY is not set: text chat works, voice input is disabled.")

app = FastAPI(title="EDITH", version="1.0")

# The PWA is served from this same server, so it needs no cross-origin access.
# Only local development origins are allowed in addition.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        f"http://localhost:{settings.PORT}",
        f"http://127.0.0.1:{settings.PORT}",
    ],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-EDITH-PIN"],
)

STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatRequest(BaseModel):
    """Body of a text chat request."""

    message: str
    session_id: str = "default"
    speak: bool = True


# Wrong-PIN protection. It is global rather than per visitor because a hosting
# proxy hides who is really connecting. Too many wrong guesses block every PIN
# check for a while, even a correct one, which makes guessing impractical.
MAX_WRONG_PINS = 10
WRONG_PIN_WINDOW_SECONDS = 600
LOCKOUT_SECONDS = 600
_wrong_pin_times: deque[float] = deque()
_locked_until = 0.0


def verify_pin(
    x_edith_pin: str | None = Header(default=None, alias="X-EDITH-PIN"),
) -> None:
    """Reject requests that do not carry the correct access PIN."""
    global _locked_until
    now = time.monotonic()
    if now < _locked_until:
        minutes = max(1, math.ceil((_locked_until - now) / 60))
        raise HTTPException(
            status_code=429,
            detail=f"Too many wrong PIN attempts. Try again in {minutes} minute(s).",
        )

    # Comparing bytes lets compare_digest handle non-ASCII input safely.
    if x_edith_pin is not None and hmac.compare_digest(
        x_edith_pin.encode("utf-8"), settings.EDITH_ACCESS_PIN.encode("utf-8")
    ):
        return

    # An absent or empty PIN is not a guess, so it does not count.
    if x_edith_pin:
        _wrong_pin_times.append(now)
        while _wrong_pin_times and now - _wrong_pin_times[0] > WRONG_PIN_WINDOW_SECONDS:
            _wrong_pin_times.popleft()
        if len(_wrong_pin_times) >= MAX_WRONG_PINS:
            _locked_until = now + LOCKOUT_SECONDS
            _wrong_pin_times.clear()
            logger.warning("Too many wrong PIN attempts: PIN checks locked for a while.")
    raise HTTPException(status_code=401, detail="Invalid or missing access PIN.")


@contextmanager
def _http_errors() -> Iterator[None]:
    """Convert service exceptions into clean HTTP errors."""
    try:
        yield
    except (STTError, LLMError, StorageError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


async def _speak(text: str) -> str | None:
    """Return base64 MP3 for the text, or None if speech is unavailable."""
    try:
        audio = await tts.synthesize(text)
    except Exception as exc:
        # The text reply must still reach the user if the voice fails.
        logger.warning("Text-to-speech failed: %s", type(exc).__name__)
        return None
    return base64.b64encode(audio).decode("ascii") if audio else None


def _static_file(name: str, media_type: str) -> FileResponse:
    """Serve one frontend file from the static folder."""
    path = STATIC_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"static/{name} was not found.")
    return FileResponse(path, media_type=media_type)


@app.get("/")
def index() -> FileResponse:
    """Serve the chat interface."""
    return _static_file("index.html", "text/html")


@app.get("/manifest.json")
def manifest() -> FileResponse:
    """Serve the PWA manifest from the site root."""
    return _static_file("manifest.json", "application/manifest+json")


@app.get("/api/health")
def health() -> dict[str, str]:
    """Report that the server is running. No PIN required."""
    return {"status": "ok", "assistant": "EDITH", "version": "1.0"}


@app.get("/api/history", dependencies=[Depends(verify_pin)])
def get_history(session_id: str = "default") -> dict[str, Any]:
    """Return recent messages so every device shows the same conversation."""
    with _http_errors():
        return {"messages": context.get_history_for_ui(session_id)}


@app.delete("/api/history", dependencies=[Depends(verify_pin)])
def delete_history(session_id: str = "default") -> dict[str, str]:
    """Delete the messages of one session."""
    with _http_errors():
        context.clear_session(session_id)
    return {"status": "cleared"}


@app.post("/api/chat", dependencies=[Depends(verify_pin)])
async def chat(req: ChatRequest) -> dict[str, str | None]:
    """Answer a typed message, optionally with spoken audio."""
    with _http_errors():
        reply = await controller.handle_message(
            req.message, session_id=req.session_id, source="text"
        )
    audio_b64 = await _speak(reply) if req.speak else None
    return {"reply": reply, "audio_base64": audio_b64, "mime_type": AUDIO_MIME_TYPE}


@app.post("/api/voice", dependencies=[Depends(verify_pin)])
async def voice(
    audio: UploadFile = File(...),
    session_id: str = Form("default"),
    speak: bool = Form(True),
) -> dict[str, str | None]:
    """Transcribe a recording, answer it, and optionally speak the answer."""
    audio_bytes = await audio.read(MAX_UPLOAD_BYTES)
    with _http_errors():
        transcript = await stt.transcribe(
            audio_bytes, filename=audio.filename or "audio.webm"
        )
        reply = await controller.handle_message(
            transcript, session_id=session_id, source="voice"
        )
    audio_b64 = await _speak(reply) if speak else None
    return {
        "transcript": transcript,
        "reply": reply,
        "audio_base64": audio_b64,
        "mime_type": AUDIO_MIME_TYPE,
    }


if __name__ == "__main__":
    uvicorn.run("main:app", host=settings.HOST, port=settings.PORT, reload=True)
