"""Typed errors used by the pipeline and report layer."""

from __future__ import annotations


class NCMStudioError(Exception):
    """Base error carrying a stable, report-friendly error code."""

    code = "NCMSTUDIO_ERROR"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        self.detail = detail


class NotNCMError(NCMStudioError):
    code = "INVALID_NCM_MAGIC"


class CorruptNCMError(NCMStudioError):
    code = "CORRUPT_NCM"


class NCMKeyError(NCMStudioError):
    code = "NCM_KEY_DECRYPT_FAILED"


class NCMMetaError(NCMStudioError):
    code = "NCM_METADATA_DECRYPT_FAILED"


class UnsupportedAudioFormatError(NCMStudioError):
    code = "UNSUPPORTED_AUDIO_FORMAT"


class AudioDecodeError(NCMStudioError):
    code = "AUDIO_DECODE_FAILED"


class AudioInvariantError(NCMStudioError):
    code = "AUDIO_VERIFY_FAILED"


class TaggingError(NCMStudioError):
    code = "TAGGING_FAILED"


class LyricEncodingError(NCMStudioError):
    code = "LYRIC_ENCODING_UNSUPPORTED"


class LyricParseError(NCMStudioError):
    code = "LYRIC_PARSE_FAILED"


class PublishError(NCMStudioError):
    code = "PUBLISH_FAILED"


class CancelledTask(Exception):
    """Internal control-flow signal; never shown as a failure."""


class OnlineError(NCMStudioError):
    """Network/API failure. ``kind`` separates timeout, rate limit, etc."""

    retryable = True

    def __init__(
        self,
        message: str,
        *,
        kind: str = "api_error",
        status: int | None = None,
        retryable: bool | None = None,
    ):
        self.kind = kind
        self.status = status
        code = {
            "timeout": "ONLINE_TIMEOUT",
            "rate_limited": "ONLINE_RATE_LIMITED",
            "network": "ONLINE_NETWORK_ERROR",
            "http": "ONLINE_HTTP_ERROR",
            "invalid_response": "ONLINE_INVALID_RESPONSE",
            "blocked_url": "ONLINE_BLOCKED_URL",
            "not_found": "ONLINE_NOT_FOUND",
        }.get(kind, "ONLINE_API_ERROR")
        if retryable is None:
            retryable = kind in ("timeout", "rate_limited", "network", "http", "invalid_response")
        super().__init__(message, code=code, retryable=retryable)
