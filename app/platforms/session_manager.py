from __future__ import annotations

from enum import Enum


class SessionStatus(str, Enum):
    NOT_CONFIGURED = "not_configured"  # no persistent profile used for this run
    AUTHENTICATED = "authenticated"
    SESSION_EXPIRED = "session_expired"
    UNKNOWN = "unknown"  # a profile is used but status could not be determined


def status_from_nav_label(label: str | None, *, signed_out_marker: str = "sign in") -> SessionStatus:

    if label is None:
        return SessionStatus.UNKNOWN
    return (
        SessionStatus.SESSION_EXPIRED if signed_out_marker in label.lower()
        else SessionStatus.AUTHENTICATED
    )


def status_from_signin_redirect(redirected_to_signin: bool) -> SessionStatus:
    return SessionStatus.SESSION_EXPIRED if redirected_to_signin else SessionStatus.AUTHENTICATED
