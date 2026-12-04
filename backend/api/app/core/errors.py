from fastapi import HTTPException


class CallerInputError(ValueError):
    """The request named something that doesn't exist or can't be served as
    asked. It's a normal answer for the caller, not a server fault, so Sentry
    drops it (see app.core.sentry). Subclasses ValueError so existing handlers
    keep catching it."""


class GalaxyDownHTTPException(HTTPException):
    """The 503 that says Galaxy isn't answering and when to try again.

    An outage is expected and logged as a warning where it's caught, so
    Sentry drops this one (see app.core.sentry) rather than opening an issue
    per answer. Any other 5xx, including other 503s, is still reported."""
