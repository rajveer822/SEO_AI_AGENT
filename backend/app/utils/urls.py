import ipaddress
import socket
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from fastapi import HTTPException

BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "metadata", "instance-data"}
BLOCKED_IPS = {"169.254.169.254", "100.100.100.200"}


def normalize_url(value: str, base: str | None = None) -> str:
    raw = urljoin(base, value.strip()) if base else value.strip()
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("Only HTTP and HTTPS URLs are supported")
    if not parts.hostname or parts.username or parts.password:
        raise ValueError("Enter a valid public website URL without embedded credentials")
    host = parts.hostname.lower().rstrip(".")
    display_host = f"[{host}]" if ":" in host else host
    port = parts.port
    netloc = display_host if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443) else f"{display_host}:{port}"
    path = parts.path or "/"
    sensitive_keys = {"token", "access_token", "refresh_token", "jwt", "session", "sessionid", "password", "passwd",
                      "secret", "api_key", "apikey", "key", "auth", "authorization", "signature", "sig", "credential", "code"}
    safe_query = urlencode([(key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
                            if key.lower().replace("-", "_") not in sensitive_keys])
    return urlunsplit((scheme, netloc, path, safe_query, ""))


def domain_from_url(value: str) -> str:
    parts = urlsplit(value)
    if not parts.hostname:
        raise ValueError("Invalid URL")
    return parts.hostname.lower().rstrip(".")


def validate_public_destination(url: str) -> None:
    """Reject non-public IPs and hostnames before every crawler request."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Only HTTP and HTTPS URLs are allowed")
    host = parts.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTS or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("Local and metadata destinations are blocked")
    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addresses = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)}
        except OSError as exc:
            raise ValueError(f"Could not resolve website host: {exc}") from exc
    if not addresses:
        raise ValueError("Website host did not resolve")
    for address in addresses:
        if str(address) in BLOCKED_IPS or not address.is_global:
            raise ValueError("Private, reserved, and metadata network destinations are blocked")

