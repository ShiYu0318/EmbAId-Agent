import ipaddress
import urllib.error
import urllib.parse
import urllib.request


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_loopback_http_url(url: str) -> tuple[str | None, str | None]:
    """Validate Ollama URL syntax and return a proxy-independent loopback URL."""
    if any(ord(char) < 33 or 127 <= ord(char) <= 159 for char in url):
        return None, "invalid_url"
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None, "invalid_url"
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or "\\" in parts.netloc
        or parts.query
        or parts.fragment
    ):
        return None, "invalid_url"
    host = parts.hostname.lower()
    if host == "localhost":
        # Avoid resolver/proxy routing surprises for the conventional local URL.
        host = "127.0.0.1"
    else:
        try:
            if not ipaddress.ip_address(host).is_loopback:
                return None, "not_loopback"
        except ValueError:
            return None, "not_loopback"
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{port}" if port is not None else "")
    return urllib.parse.urlunsplit(
        (parts.scheme.lower(), netloc, parts.path.rstrip("/"), "", "")
    ), None


def open_without_redirect(request: urllib.request.Request, timeout: float):
    """Open one bounded local HTTP request without proxies or redirects."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirectHandler
    )
    return opener.open(request, timeout=timeout)
