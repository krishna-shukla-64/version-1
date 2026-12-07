"""Swappable async adapter for EDITH's cloud language model providers."""

import asyncio
import logging
from typing import Any

from config import Settings

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 30
_VALID_ROLES = ("user", "assistant")
_EMPTY_REPLY = "The AI model returned an empty response."


class LLMError(Exception):
    """Raised for any language model failure. Messages are safe to show to users."""


class LLMClient:
    """Generate replies using the provider selected in the settings."""

    def __init__(self, settings: Settings) -> None:
        """Store the settings and create the SDK client for the chosen provider."""
        self.settings = settings
        self._client: Any = self._create_client()

    def _create_client(self) -> Any:
        """Import and construct only the SDK that the selected provider needs."""
        provider = self.settings.LLM_PROVIDER
        try:
            if provider == "gemini":
                from google import genai
                from google.genai import types

                return genai.Client(
                    api_key=self.settings.GEMINI_API_KEY,
                    # google-genai expects the timeout in milliseconds.
                    http_options=types.HttpOptions(timeout=_TIMEOUT_SECONDS * 1000),
                )
            if provider == "groq":
                from groq import AsyncGroq

                return AsyncGroq(
                    api_key=self.settings.GROQ_API_KEY,
                    timeout=_TIMEOUT_SECONDS,
                    max_retries=1,
                )
            if provider == "openai":
                from openai import AsyncOpenAI

                return AsyncOpenAI(
                    api_key=self.settings.OPENAI_API_KEY,
                    timeout=_TIMEOUT_SECONDS,
                    max_retries=1,
                )
        except ImportError:
            raise LLMError(
                f"The package for the '{provider}' provider is not installed. "
                "Run: pip install -r requirements.txt"
            ) from None
        except Exception as exc:
            logger.error("Could not create %s client (%s)", provider, type(exc).__name__)
            raise LLMError(
                f"Could not start the '{provider}' AI client. Check your settings."
            ) from None
        raise LLMError("Unsupported LLM_PROVIDER. Use gemini, groq, or openai.")

    async def generate_reply(
        self, system_prompt: str, messages: list[dict[str, str]]
    ) -> str:
        """Return the model's reply to a conversation.

        Args:
            system_prompt: Instructions that define the assistant's behaviour.
            messages: Oldest-first dicts with "role" ("user" or "assistant")
                and "content".

        Raises:
            LLMError: If the input is invalid, the request fails or times out,
                or the reply is empty.
        """
        self._validate_messages(messages)
        callers = {
            "gemini": self._call_gemini,
            "groq": self._call_groq,
            "openai": self._call_openai,
        }
        call = callers[self.settings.LLM_PROVIDER]
        try:
            # Hard limit on the whole request, including any SDK retries.
            reply = await asyncio.wait_for(
                call(system_prompt, messages), timeout=_TIMEOUT_SECONDS
            )
        except LLMError:
            raise
        except Exception as exc:
            raise self._to_llm_error(exc) from None

        text = (reply or "").strip()
        if not text:
            raise LLMError(_EMPTY_REPLY)
        return text

    async def _call_gemini(
        self, system_prompt: str, messages: list[dict[str, str]]
    ) -> str | None:
        """Send the conversation to Gemini."""
        from google.genai import types

        contents = [
            types.Content(
                role="model" if message["role"] == "assistant" else "user",
                parts=[types.Part(text=message["content"])],
            )
            for message in messages
        ]
        response = await self._client.aio.models.generate_content(
            model=self.settings.LLM_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(system_instruction=system_prompt),
        )
        return response.text

    async def _call_groq(
        self, system_prompt: str, messages: list[dict[str, str]]
    ) -> str | None:
        """Send the conversation to Groq."""
        return await self._call_chat_completions(system_prompt, messages)

    async def _call_openai(
        self, system_prompt: str, messages: list[dict[str, str]]
    ) -> str | None:
        """Send the conversation to OpenAI."""
        return await self._call_chat_completions(system_prompt, messages)

    async def _call_chat_completions(
        self, system_prompt: str, messages: list[dict[str, str]]
    ) -> str | None:
        """Shared request shape for the Groq and OpenAI chat completion APIs."""
        response = await self._client.chat.completions.create(
            model=self.settings.LLM_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                *(
                    {"role": message["role"], "content": message["content"]}
                    for message in messages
                ),
            ],
        )
        if not response.choices:
            return None
        return response.choices[0].message.content

    @staticmethod
    def _validate_messages(messages: list[dict[str, str]]) -> None:
        """Reject conversations that no provider could answer."""
        if not messages:
            raise LLMError("There is no message to send to the AI model.")
        for message in messages:
            if message.get("role") not in _VALID_ROLES or not message.get("content"):
                raise LLMError("The conversation contains an invalid message.")

    def _safe_detail(self, exc: Exception) -> str:
        """Return the provider's error text for the log, with API keys hidden."""
        detail = " ".join(str(exc).split())
        for key in (
            self.settings.GEMINI_API_KEY,
            self.settings.GROQ_API_KEY,
            self.settings.OPENAI_API_KEY,
        ):
            if key:
                detail = detail.replace(key, "[hidden]")
        return detail[:400]

    def _to_llm_error(self, exc: Exception) -> LLMError:
        """Convert an SDK or network exception into a safe, readable error."""
        provider = self.settings.LLM_PROVIDER
        # Groq and OpenAI errors expose `status_code`; google-genai uses `code`.
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        kind = type(exc).__name__
        logger.warning(
            "%s request failed (%s, status=%s): %s",
            provider, kind, status, self._safe_detail(exc),
        )

        if isinstance(exc, asyncio.TimeoutError) or "Timeout" in kind:
            message = "The AI model took too long to respond. Please try again."
        elif status in (401, 403):
            message = f"The AI service rejected the API key. Check your {provider.upper()}_API_KEY."
        elif status == 404:
            message = "The AI model was not found. Check LLM_MODEL in your settings."
        elif status == 429:
            message = "The AI service rate limit or quota was reached. Please try again later."
        elif status == 400:
            message = "The AI service rejected the request. Check LLM_MODEL and your API key."
        elif isinstance(status, int) and status >= 500:
            message = "The AI service is having problems right now. Please try again shortly."
        elif "Connect" in kind:
            message = "Could not reach the AI service. Check your internet connection."
        else:
            message = "The AI request failed. Please try again."
        return LLMError(message)
