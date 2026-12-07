from google import genai
from google.genai import types
from config import Settings


class STTError(Exception):
    """Raised when speech-to-text transcription fails."""


class SpeechToText:
    """Transcribes audio recordings using Gemini's native audio capabilities."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        if settings.GEMINI_API_KEY:
            self.client = genai.Client(api_key=settings.GEMINI_API_KEY)
        else:
            self.client = None

    def _guess_mime_type(self, filename: str) -> str:
        lower = filename.lower()
        if lower.endswith(".mp4") or lower.endswith(".m4a"):
            return "audio/mp4"
        if lower.endswith(".ogg"):
            return "audio/ogg"
        if lower.endswith(".wav"):
            return "audio/wav"
        if lower.endswith(".mp3"):
            return "audio/mpeg"
        return "audio/webm"

    async def transcribe(self, audio_bytes: bytes, filename: str = "audio.webm") -> str:
        if self.client is None:
            raise STTError("Voice input requires GEMINI_API_KEY to be set in .env.")
        if not audio_bytes:
            raise STTError("Audio recording was empty.")
        if len(audio_bytes) > 15 * 1024 * 1024:
            raise STTError("Audio file exceeds the 15 MB limit.")

        mime_type = self._guess_mime_type(filename)

        try:
            response = await self.client.aio.models.generate_content(
                model=self.settings.LLM_MODEL,
                contents=[
                    "Transcribe the exact spoken words in this audio accurately. Return ONLY the transcript text with proper punctuation, and nothing else.",
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                ],
            )
            transcript = (response.text or "").strip()
            if not transcript:
                raise STTError("Could not detect clear speech in the recording.")
            return transcript
        except STTError:
            raise
        except Exception as exc:
            raise STTError(f"Audio transcription failed: {exc}") from exc