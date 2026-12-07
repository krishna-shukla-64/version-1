"""Interface-agnostic orchestrator joining EDITH's persona, memory window and model."""

import asyncio
import logging
from pathlib import Path

from ai.llm_client import LLMClient
from config import Settings
from conversation.context import ConversationContext, StorageError

logger = logging.getLogger(__name__)

_VALID_SOURCES = ("text", "voice")

_DEFAULT_INSTRUCTIONS = (
    'You are EDITH ("Even Dead, I will guide you"), a personal AI companion and '
    "mentor. Be warm, honest and direct. Reply in two to four natural spoken "
    "sentences without markdown, and ask at most one follow-up question. You are "
    "an AI: never claim to be human or to have feelings, never diagnose health "
    "conditions, and never claim to remember things or to have completed actions "
    "when you have not. Never use guilt, shame, fear or manipulation. If someone "
    "may be in danger, urge them to contact emergency services and a trusted person."
)


class ConversationController:
    """Handle one user message from any interface and return EDITH's reply."""

    def __init__(
        self, settings: Settings, llm_client: LLMClient, context: ConversationContext
    ) -> None:
        """Store the collaborators and check the instructions file at startup."""
        self.settings = settings
        self.llm_client = llm_client
        self.context = context
        # Loading now surfaces a missing or empty file as soon as the app starts.
        self.load_instructions()

    def load_instructions(self) -> str:
        """Return the persona prompt, or a short default if the file is unusable."""
        path = Path(self.settings.INSTRUCTIONS_PATH)
        try:
            # utf-8-sig also removes the byte order mark some Windows editors add.
            instructions = path.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError) as exc:
            logger.warning(
                "Could not read instructions file '%s' (%s). Using the default prompt.",
                path,
                type(exc).__name__,
            )
            return _DEFAULT_INSTRUCTIONS
        if not instructions:
            logger.warning(
                "Instructions file '%s' is empty. Using the default prompt.", path
            )
            return _DEFAULT_INSTRUCTIONS
        return instructions

    async def handle_message(
        self, user_text: str, session_id: str = "default", source: str = "text"
    ) -> str:
        """Generate a reply and, only if that succeeds, save both messages.

        Args:
            user_text: What the user typed or said.
            session_id: Conversation to continue.
            source: How the user's message arrived, "text" or "voice".

        If the online database fails after the reply, the reply is still
        returned and the error is logged.

        Raises:
            ValueError: If the message is blank or the source is invalid.
            LLMError: If the model cannot produce a reply. Nothing is saved.
            StorageError: If the recent history cannot be loaded.
        """
        user_text = user_text.strip()
        if not user_text:
            raise ValueError("Message cannot be empty.")
        # Checked before the model call so a bad value never wastes a request.
        if source not in _VALID_SOURCES:
            raise ValueError("source must be 'text' or 'voice'.")

        # The new message is not in the database yet, so it appears only once.
        # Storage calls may wait on the network, so they run off the event loop.
        history = await asyncio.to_thread(self.context.get_recent_messages, session_id)
        prompt_messages = [*history, {"role": "user", "content": user_text}]
        # Reloaded every turn so persona edits apply without a restart.
        reply = await self.llm_client.generate_reply(
            system_prompt=self.load_instructions(), messages=prompt_messages
        )

        try:
            await asyncio.to_thread(
                self.context.add_message, session_id, "user", user_text, source
            )
            await asyncio.to_thread(
                self.context.add_message, session_id, "assistant", reply, "text"
            )
        except StorageError as exc:
            # The user already waited for this answer, so still deliver it.
            logger.error("Could not save the conversation: %s", exc)
        return reply
