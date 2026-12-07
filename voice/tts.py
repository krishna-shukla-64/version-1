"""Text-to-speech for EDITH using Microsoft Edge neural voices via edge-tts."""

import asyncio
import logging
import re

import edge_tts

from config import Settings

logger = logging.getLogger(__name__)

_MAX_SPOKEN_CHARS = 1500
_TIMEOUT_SECONDS = 30
_CODE_PLACEHOLDER = "I have written the code in the chat."

# A closed fence, or an unclosed one that runs to the end of the text.
_CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
# [label](url) and ![alt](url), allowing one level of parentheses inside the URL.
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")
# A raw URL, leaving any closing punctuation of the sentence in place.
_RAW_URL = re.compile(r"<?https?://[^\s<>]*[^\s<>.,!?;:'\")\]]>?", re.IGNORECASE)
# Horizontal rules and table separator rows such as --- or |---|:--:|
_RULE_LINE = re.compile(r"^[ \t]*[|:\-*_=][ \t|:\-*_=]{2,}$", re.MULTILINE)
_BLOCKQUOTE = re.compile(r"^[ \t]*(?:>[ \t]*)+", re.MULTILINE)
_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE)
_BULLET = re.compile(r"^[ \t]*[-*+•][ \t]+", re.MULTILINE)
_MULTIPLY = re.compile(r"(?<=\d)[ \t]*\*[ \t]*(?=\d)")
_UNDERSCORE_ITALIC = re.compile(r"(?<!\w)_([^_\n]+)_(?!\w)")
_INLINE_SYMBOLS = re.compile(r"\*|__|`")
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s|$)")


class TTSError(Exception):
    """Raised when speech cannot be generated. Messages are safe to show to users."""


def clean_text_for_speech(text: str) -> str:
    """Turn model output into plain text that sounds natural when read aloud."""
    text = _CODE_BLOCK.sub(f"\n{_CODE_PLACEHOLDER}\n", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _RAW_URL.sub("", text)
    text = _RULE_LINE.sub("", text)
    text = _BLOCKQUOTE.sub("", text)
    text = _HEADING.sub("", text)
    text = _BULLET.sub("", text)
    text = _MULTIPLY.sub(" times ", text)
    text = _INLINE_SYMBOLS.sub("", text)
    text = _UNDERSCORE_ITALIC.sub(r"\1", text)
    text = text.replace("|", " ")
    return _limit_length(_join_lines(text))


def _join_lines(text: str) -> str:
    """Merge lines into one paragraph, adding periods so the voice pauses."""
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        # Skip lines left with nothing pronounceable.
        if not any(char.isalnum() for char in line):
            continue
        if line[-1].isalnum():
            line += "."
        lines.append(line)
    joined = " ".join(lines)
    # Close gaps left before punctuation by removed URLs.
    return re.sub(r" +([.,!?;:])(?=\s|$)", r"\1", joined)


def _limit_length(text: str) -> str:
    """Cap the text, preferring to cut at the end of a sentence."""
    if len(text) <= _MAX_SPOKEN_CHARS:
        return text
    # One extra character lets the lookahead see what follows the final period.
    window = text[: _MAX_SPOKEN_CHARS + 1]
    ends = [m.end() for m in _SENTENCE_END.finditer(window) if m.end() <= _MAX_SPOKEN_CHARS]
    if ends:
        return window[: ends[-1]]
    cut = window[:_MAX_SPOKEN_CHARS].rsplit(" ", 1)[0]
    return cut[: _MAX_SPOKEN_CHARS - 1].rstrip(",;:- ") + "."


class TextToSpeech:
    """Generate MP3 speech entirely in memory."""

    def __init__(self, settings: Settings) -> None:
        """Store the configured voice."""
        self.voice = settings.TTS_VOICE

    async def synthesize(self, text: str) -> bytes:
        """Return MP3 bytes for the text, or b"" if there is nothing to say.

        Raises:
            TTSError: If the voice service fails, times out, or returns no audio.
        """
        cleaned_text = clean_text_for_speech(text)
        if not cleaned_text:
            return b""

        try:
            audio = await asyncio.wait_for(
                self._stream_audio(cleaned_text), timeout=_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            raise TTSError("Voice generation took too long.") from None
        except Exception as exc:
            logger.warning("Speech synthesis failed (%s)", type(exc).__name__)
            raise TTSError(
                "Voice generation failed. Check your internet connection and TTS_VOICE."
            ) from None

        if not audio:
            raise TTSError("Voice generation returned no audio.")
        return audio

    async def _stream_audio(self, text: str) -> bytes:
        """Collect the audio chunks from edge-tts into memory."""
        communicate = edge_tts.Communicate(text, self.voice)
        audio_buffer = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_buffer.extend(chunk["data"])
        return bytes(audio_buffer)
