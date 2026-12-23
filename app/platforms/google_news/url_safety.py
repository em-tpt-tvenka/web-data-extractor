"""SSRF guard for operator-configured outbound URLs (publisher RSS feeds
today; any future user-supplied URL fetch should reuse this). Only
``http``/``https`` with a public, resolvable host is allowed -- loopback,
link-local, private, multicast and reserved ranges are rejected before any
request is made, for every address a hostname resolves to (not just the
first), so a DNS answer that mixes a public and a private IP is still
rejected."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


def is_safe_feed_url(url: str) -> tuple[bool, str]:
    """Returns ``(ok, reason)``. ``reason`` is empty when ``ok`` is True."""
    try:
        parsed = urlparse((url or "").strip())
    except ValueError as exc:
        return False, f"malformed URL: {exc}"

    if parsed.scheme not in ("http", "https"):
        return False, f"unsupported scheme {parsed.scheme!r} (only http/https allowed)"
    host = parsed.hostname
    if not host:
        return False, "URL has no host"

    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        return False, f"could not resolve host {host!r}: {exc}"

    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            return False, f"host {host!r} resolves to a non-public address ({addr})"
    return True, ""
