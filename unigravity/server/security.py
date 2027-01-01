"""HTTP boundary helpers: localhost guard, proxy-aware base URL, and form parsing."""

from __future__ import annotations

from urllib.parse import parse_qs

from fastapi import HTTPException, Request

from unigravity.config import PORT


def require_localhost(request: Request) -> None:
    """Block public Tailscale Funnel callers from accessing local UI or control APIs."""
    client_host = request.client.host if request.client else ""
    if "x-forwarded-host" in request.headers or client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="Localhost access only.")
    # A notebook webview also runs on loopback. It must not drive the local UI APIs.
    if request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if (request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
                or (origin is not None and origin != f"http://{request.headers.get('host')}")):
            raise HTTPException(403, "Cross-origin request denied.")


def get_base_url(request: Request) -> str:
    """Resolve the public HTTPS base URL when behind Tailscale Funnel or reverse proxy."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", f"127.0.0.1:{PORT}"))
    return f"{proto}://{host}"


async def read_form_body(request: Request) -> dict[str, str]:
    """Parse application/x-www-form-urlencoded body without requiring python-multipart."""
    raw = (await request.body()).decode("utf-8")
    parsed = parse_qs(raw, keep_blank_values=True)
    return {k: v[0] if v else "" for k, v in parsed.items()}
