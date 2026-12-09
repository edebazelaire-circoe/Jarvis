class JarvisError(Exception):
    """Base exception for expected Jarvis failures."""


class ConfigurationError(JarvisError):
    pass


class ProviderError(JarvisError):
    def __init__(self, provider: str, operation: str, message: str, *, retryable: bool = False,
                 status_code: int | None = None, provider_message: str | None = None) -> None:
        super().__init__(message)
        self.provider = provider
        self.operation = operation
        self.retryable = retryable
        #: HTTP status of the provider's refusal, `None` for a timeout or a network failure.
        self.status_code = status_code
        #: The provider's own short explanation, already sanitized by the adapter (no key, bounded), or `None`.
        self.provider_message = provider_message


class StateTransitionError(JarvisError):
    pass


class ActionPolicyError(JarvisError):
    pass


class MemorySecurityError(JarvisError):
    pass


class AudioDeviceError(JarvisError):
    pass
