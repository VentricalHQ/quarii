"""SSRF protection.

Quarri fetches arbitrary URLs on behalf of users, from a machine that also hosts other
services. Every connection must therefore be proven to go to a public internet address.

Two layers:
  1. validate_url(): cheap syntactic checks (scheme, port, no credentials, no private IP literal).
  2. GuardBackend: resolves the hostname *at connect time*, rejects the connection unless every
     resolved address is public, and connects to the validated IP itself. Because the check and the
     connection use the same address, DNS-rebinding tricks cannot slip a private IP in afterwards.
     Redirect hops go through the same path because each hop opens a new connection.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import anyio
import httpcore
import httpx

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})

# Prefixes Python considers "global" but that can smuggle an IPv4 address inside.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_SIX_TO_FOUR = ipaddress.ip_network("2002::/16")
_TEREDO = ipaddress.ip_network("2001::/32")


class BlockedTarget(Exception):
    """The URL or the address it resolves to is not allowed."""


def ip_is_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr in _NAT64 or addr in _SIX_TO_FOUR or addr in _TEREDO:
            return False
    return addr.is_global and not addr.is_multicast


def validate_url(url: str) -> str:
    """Syntactic validation. Returns the normalized URL or raises BlockedTarget."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise BlockedTarget(f"invalid URL: {exc}") from exc
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise BlockedTarget("only http and https URLs are allowed")
    if not parts.hostname:
        raise BlockedTarget("URL has no host")
    if parts.username or parts.password:
        raise BlockedTarget("URLs with embedded credentials are not allowed")
    effective_port = port or (443 if parts.scheme.lower() == "https" else 80)
    if effective_port not in ALLOWED_PORTS:
        raise BlockedTarget(f"port {effective_port} is not allowed")
    host = parts.hostname
    if _looks_like_ip(host) and not ip_is_public(host):
        raise BlockedTarget("address is not a public internet address")
    if host.lower() in {"localhost", "metadata.google.internal"} or host.lower().endswith(
        (".localhost", ".internal", ".local")
    ):
        raise BlockedTarget("host name is not a public internet host")
    return parts.geturl()


def _looks_like_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    # Decimal/hex/octal IPv4 forms such as http://2130706433/ or http://0x7f.1/
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


async def resolve_public(host: str) -> list[str]:
    """Resolve host and require that every address is public."""
    try:
        infos = await anyio.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise BlockedTarget(f"could not resolve {host}") from exc
    ips = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not ips:
        raise BlockedTarget(f"could not resolve {host}")
    bad = [ip for ip in ips if not ip_is_public(ip)]
    if bad:
        raise BlockedTarget(f"{host} resolves to a non-public address")
    return ips


class GuardBackend(httpcore.AnyIOBackend):
    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        ips = await resolve_public(host)
        last: Exception | None = None
        for ip in ips:
            try:
                return await super().connect_tcp(
                    ip,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except httpcore.ConnectError as exc:
                last = exc
        raise last or httpcore.ConnectError(f"could not connect to {host}")


class GuardedTransport(httpx.AsyncHTTPTransport):
    """httpx transport whose sockets can only reach public addresses. Proxies are ignored."""

    def __init__(self) -> None:
        super().__init__(retries=0)
        self._pool = httpcore.AsyncConnectionPool(
            network_backend=GuardBackend(),
            max_connections=20,
            max_keepalive_connections=5,
            keepalive_expiry=10.0,
        )
