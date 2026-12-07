"""Validated configuration for EDITH, loaded from environment variables and `.env`."""

from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PIN_PLACEHOLDER = "change_this_to_your_secret_pin"
_PIN_MIN_LENGTH = 4
_PIN_HELP = (
    f"Add EDITH_ACCESS_PIN to your .env file with your own secret PIN "
    f"(at least {_PIN_MIN_LENGTH} characters)."
)


class Settings(BaseSettings):
    """All runtime settings for EDITH v1.0."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Keeps raw input values (which may be secrets) out of validation errors.
        hide_input_in_errors=True,
    )

    LLM_PROVIDER: Literal["gemini", "groq", "openai"] = "gemini"
    LLM_MODEL: str = "gemini-2.5-flash"

    # repr=False keeps secrets out of printed or logged Settings objects.
    GEMINI_API_KEY: str | None = Field(default=None, repr=False)
    GROQ_API_KEY: str | None = Field(default=None, repr=False)
    OPENAI_API_KEY: str | None = Field(default=None, repr=False)

    # Optional online database. Leave both empty to use the local SQLite file.
    TURSO_DATABASE_URL: str | None = None
    TURSO_AUTH_TOKEN: str | None = Field(default=None, repr=False)

    STT_MODEL: str = "whisper-large-v3-turbo"
    TTS_VOICE: str = "en-US-AriaNeural"

    EDITH_ACCESS_PIN: str = Field(repr=False)

    DATABASE_PATH: str = "data/edith.db"
    MAX_CONTEXT_MESSAGES: int = 16
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    INSTRUCTIONS_PATH: str = "personality/instructions.txt"

    @model_validator(mode="before")
    @classmethod
    def require_pin(cls, data: Any) -> Any:
        """Replace the generic 'field required' error with a helpful message."""
        if isinstance(data, dict) and data.get("EDITH_ACCESS_PIN") is None:
            raise ValueError(f"EDITH_ACCESS_PIN is missing. {_PIN_HELP}")
        return data

    @field_validator(
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "OPENAI_API_KEY",
        "TURSO_DATABASE_URL",
        "TURSO_AUTH_TOKEN",
    )
    @classmethod
    def normalize_api_key(cls, value: str | None) -> str | None:
        """Treat blank values and untouched template placeholders as not set."""
        if value is None:
            return None
        value = value.strip()
        if not value or (value.startswith("your_") and value.endswith("_here")):
            return None
        return value

    @field_validator("TURSO_DATABASE_URL")
    @classmethod
    def normalize_turso_url(cls, value: str | None) -> str | None:
        """Accept the libsql:// address Turso shows and use its https:// form."""
        if value is None:
            return None
        if value.startswith("libsql://"):
            value = "https://" + value[len("libsql://"):]
        if not value.startswith("https://"):
            raise ValueError(
                "TURSO_DATABASE_URL must start with libsql:// or https:// "
                "(copy it from the Turso dashboard)."
            )
        return value.rstrip("/")

    @field_validator("EDITH_ACCESS_PIN")
    @classmethod
    def validate_pin(cls, value: str) -> str:
        """Reject the template placeholder and PINs that are too short."""
        value = value.strip()
        if value == _PIN_PLACEHOLDER:
            raise ValueError(f"EDITH_ACCESS_PIN is still the placeholder. {_PIN_HELP}")
        if len(value) < _PIN_MIN_LENGTH:
            raise ValueError(f"EDITH_ACCESS_PIN is too short. {_PIN_HELP}")
        return value

    @model_validator(mode="after")
    def validate_provider_and_context(self) -> "Settings":
        """Check the selected provider has a key and the context size is in range."""
        required_key = f"{self.LLM_PROVIDER.upper()}_API_KEY"
        if not getattr(self, required_key):
            raise ValueError(
                f"LLM_PROVIDER is '{self.LLM_PROVIDER}' but {required_key} is not set. "
                f"Add {required_key}=<your key> to your .env file."
            )
        if not 2 <= self.MAX_CONTEXT_MESSAGES <= 100:
            raise ValueError("MAX_CONTEXT_MESSAGES must be between 2 and 100.")
        if bool(self.TURSO_DATABASE_URL) != bool(self.TURSO_AUTH_TOKEN):
            raise ValueError(
                "Set both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in your .env, or neither."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loading and validating them only once."""
    return Settings()
