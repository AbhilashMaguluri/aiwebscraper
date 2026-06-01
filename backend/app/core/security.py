from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
from urllib.parse import urlparse, urlunparse


CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
WHITESPACE_RE = re.compile(r"\s+")


def sanitize_text_input(value: str, *, max_len: int = 4000) -> str:
    cleaned = CONTROL_CHARS_RE.sub("", value)
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").strip()
    cleaned = WHITESPACE_RE.sub(" ", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Only HTTP/HTTPS URLs are supported")
    if not parsed.netloc:
        raise ValueError("URL must include hostname")

    path = parsed.path or "/"
    normalized = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        path=path,
        fragment="",
    )
    return urlunparse(normalized)


def sha256_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # NAT64 well-known prefix (64:ff9b::/96) wraps public IPv4 addresses.
    # Python classifies these as "reserved", but they are safe for crawling.
    if isinstance(ip, ipaddress.IPv6Address):
        nat64_prefix = ipaddress.IPv6Network("64:ff9b::/96")
        if ip in nat64_prefix:
            return True
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def is_public_hostname(hostname: str, allow_private: bool = False) -> bool:
    host = hostname.strip().lower()
    if not host:
        return False
    
    if host == "localhost" or host.endswith(".local"):
        return allow_private

    try:
        direct_ip = ipaddress.ip_address(host)
        return allow_private or _is_public_ip(direct_ip)
    except ValueError:
        pass

    try:
        resolved = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False

    if not resolved:
        return False

    # Accept if AT LEAST ONE resolved address is public.
    # This handles dual-stack hosts where one address family might be
    # NAT64/reserved while the other is a normal public IP.
    has_public = False
    has_dangerous = False
    for item in resolved:
        address = item[4][0]
        ip = ipaddress.ip_address(address)
        if _is_public_ip(ip):
            has_public = True
        elif ip.is_private or ip.is_loopback:
            has_dangerous = True

    if allow_private:
        return True
    # Block only if there's a genuinely dangerous (private/loopback) address
    # and no public address at all.
    if has_dangerous and not has_public:
        return False
    return has_public or (not has_dangerous)


def is_safe_crawl_url(url: str, allow_private: bool = False) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username or parsed.password:
        return False
    if not parsed.hostname:
        return False
    return is_public_hostname(parsed.hostname, allow_private=allow_private)
