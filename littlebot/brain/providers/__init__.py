"""The text-model providers' shared types (``base``), Claude (``claude``) and the call timer (``timing``).
ChatGPT is littlebot/chatgpt/responses.py."""

from littlebot.brain.providers.base import (
    AuthenticationError, BaseProvider, Message, NetworkError, ProviderError, ProviderReply, ProviderTimeoutError,
    RateLimitError,
)

# Alias matching the error names used in the docs ("TimeoutError"); it is also a builtin TimeoutError.
TimeoutError = ProviderTimeoutError  # noqa: A001

__all__ = [
    "AuthenticationError", "BaseProvider", "Message", "NetworkError", "ProviderError", "ProviderReply",
    "ProviderTimeoutError", "RateLimitError", "TimeoutError",
]
