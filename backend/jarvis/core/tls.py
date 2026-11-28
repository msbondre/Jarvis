"""One shared TLS context.

Building a certificate context costs about 500 ms on Windows, and every httpx client used to build its own: once at
startup for a local Ollama that doesn't even use TLS, and again on every web search and Google call. Verification stays
ON for everything that is really https; plain-http local services simply skip TLS.
"""

import ssl
from functools import lru_cache

import certifi


@lru_cache(maxsize=1)
def context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def verify_for(url: str):
    """What to pass to httpx `verify=` for this URL: the shared verified context for https, nothing (no TLS) for http."""
    return context() if url.lower().startswith("https://") else False
