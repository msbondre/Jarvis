"""Application errors. Each carries a stable machine-readable `code` and an HTTP status.

The API layer turns any JarvisError into: {"error": {"code": ..., "message": ...}}.
"""


class JarvisError(Exception):
    code = "internal_error"
    status_code = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class ChatValidationError(JarvisError):
    code = "invalid_request"
    status_code = 422


class InvalidInputError(JarvisError):
    code = "invalid_request"
    status_code = 422


class NotFoundError(JarvisError):
    code = "not_found"
    status_code = 404


class ConfirmationRequiredError(JarvisError):
    """A destructive bulk operation was requested without the explicit confirm flag."""

    code = "confirmation_required"
    status_code = 400


class SensitiveContentError(JarvisError):
    """Text that looks like a password / card number / secret; stored only after explicit approval."""

    code = "sensitive_content"
    status_code = 422


class LimitReachedError(JarvisError):
    code = "limit_reached"
    status_code = 409


class AudioError(JarvisError):
    """The uploaded audio can't be used."""

    code = "invalid_audio"
    status_code = 400


class EmptyAudioError(AudioError):
    code = "empty_audio"
    status_code = 400


class UnsupportedAudioError(AudioError):
    code = "unsupported_audio"
    status_code = 415


class AudioTooShortError(AudioError):
    code = "audio_too_short"
    status_code = 422


class AudioTooLargeError(AudioError):
    code = "audio_too_large"
    status_code = 413


class AudioTooLongError(AudioError):
    code = "audio_too_long"
    status_code = 413


class SttUnavailableError(JarvisError):
    """Speech recognition engine isn't installed or its model can't be loaded."""

    code = "stt_unavailable"
    status_code = 503


class TranscriptionFailedError(JarvisError):
    code = "transcription_failed"
    status_code = 500


class TtsDisabledError(JarvisError):
    code = "tts_disabled"
    status_code = 503


class TtsUnavailableError(JarvisError):
    """Piper isn't installed or the voice can't be loaded/downloaded."""

    code = "tts_unavailable"
    status_code = 503


class EmptySpeechTextError(JarvisError):
    code = "empty_text"
    status_code = 422


class SpeechTextTooLongError(JarvisError):
    code = "text_too_long"
    status_code = 413


class InvalidVoiceError(JarvisError):
    code = "invalid_voice"
    status_code = 422


class SynthesisFailedError(JarvisError):
    code = "synthesis_failed"
    status_code = 500


class WakeDisabledError(JarvisError):
    code = "wake_disabled"
    status_code = 503


class WakeUnavailableError(JarvisError):
    """The wake-word models can't be loaded or downloaded."""

    code = "wake_unavailable"
    status_code = 503


class WakeBusyError(JarvisError):
    """Another window already has the wake-word engine open (only one microphone listener at a time)."""

    code = "wake_in_use"
    status_code = 409


class OllamaError(JarvisError):
    """Base class for problems talking to the local Ollama server."""

    code = "ollama_error"
    status_code = 502


class OllamaUnavailableError(OllamaError):
    code = "ollama_unavailable"
    status_code = 503


class OllamaTimeoutError(OllamaError):
    code = "ollama_timeout"
    status_code = 504


class OllamaModelNotFoundError(OllamaError):
    code = "model_not_found"
    status_code = 404
