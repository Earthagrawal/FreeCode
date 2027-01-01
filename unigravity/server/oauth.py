"""OAuth 2.1 Discovery, Dynamic Client Registration, and PKCE authorization routes."""

from __future__ import annotations

import base64
import hashlib
import html
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from unigravity.server.db import find_refresh_token, get_login_pin, get_workspace_dir, store_token
from unigravity.server.security import get_base_url, read_form_body

# Short-lived in-memory OAuth auth codes & dynamic client registrations
REGISTERED_CLIENTS: dict[str, dict[str, Any]] = {}
AUTH_CODES: dict[str, dict[str, Any]] = {}


def _is_safe_redirect_uri(uri: str) -> bool:
    parsed = urlparse((uri or "").strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _prune_expired_auth_codes(now: float) -> None:
    expired = [k for k, v in AUTH_CODES.items() if float(v.get("expires_at", 0)) < now]
    for k in expired:
        AUTH_CODES.pop(k, None)


def build_oauth_router() -> APIRouter:
    router = APIRouter()

    @router.get("/.well-known/oauth-protected-resource")
    @router.get("/.well-known/oauth-protected-resource/mcp")
    async def oauth_protected_resource(request: Request) -> dict[str, Any]:
        base = get_base_url(request)
        return {
            "resource": f"{base}/mcp",
            "authorization_servers": [base],
            "scopes_supported": ["mcp:tools"],
            "bearer_methods_supported": ["header"],
        }

    @router.get("/.well-known/oauth-authorization-server")
    @router.get("/.well-known/openid-configuration")
    async def oauth_authorization_server(request: Request) -> dict[str, Any]:
        base = get_base_url(request)
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
            "scopes_supported": ["mcp:tools"],
        }

    @router.post("/oauth/register")
    async def oauth_register(request: Request) -> JSONResponse:
        body = await request.json()
        client_id = f"mcp-client-{secrets.token_urlsafe(8)}"
        REGISTERED_CLIENTS[client_id] = {
            "client_id": client_id,
            "redirect_uris": body.get("redirect_uris", []),
            "client_name": body.get("client_name", "AI Client"),
        }
        return JSONResponse(
            status_code=201,
            content={
                "client_id": client_id,
                "client_id_issued_at": int(time.time()),
                "redirect_uris": body.get("redirect_uris", []),
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )

    @router.get("/oauth/authorize", response_class=HTMLResponse)
    async def oauth_authorize_page(
        client_id: str,
        redirect_uri: str,
        response_type: str = "code",
        state: str = "",
        code_challenge: str = "",
        code_challenge_method: str = "S256",
        scope: str = "mcp:tools",
    ) -> HTMLResponse:
        if not _is_safe_redirect_uri(redirect_uri):
            raise HTTPException(status_code=400, detail="Invalid redirect_uri scheme.")
        if code_challenge and code_challenge_method != "S256":
            raise HTTPException(status_code=400, detail="Only S256 code_challenge_method is supported.")
        ws_dir = get_workspace_dir()
        page = f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Authorize Unigravity Access</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 420px; margin: 60px auto; padding: 24px; background: #0B0D11; color: #F1F5F9; }}
    .box {{ background: #12161E; border: 1px solid #232A38; border-radius: 12px; padding: 24px; }}
    h2 {{ margin-top: 0; font-size: 20px; }}
    code {{ background: #171C26; padding: 2px 6px; border-radius: 4px; font-size: 13px; color: #93C5FD; }}
    input {{ width: 100%; box-sizing: border-box; padding: 10px; margin: 10px 0 16px; border: 1px solid #323C4F; border-radius: 6px; font-size: 16px; background: #0B0D11; color: #F1F5F9; }}
    button {{ width: 100%; padding: 11px; background: #3B82F6; color: #fff; border: 0; border-radius: 7px; font-size: 15px; font-weight: 600; cursor: pointer; }}
  </style>
</head>
<body>
  <div class="box">
    <h2>Connect AI to Unigravity</h2>
    <p>Workspace: <code>{html.escape(str(ws_dir))}</code></p>
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
      <input type="hidden" name="scope" value="{html.escape(scope)}" />
      <label for="pin">Enter your Unigravity PIN:</label>
      <input id="pin" name="pin" type="text" placeholder="e.g. A1B2C3" required autofocus />
      <button type="submit">Approve Access</button>
    </form>
  </div>
</body>
</html>"""
        return HTMLResponse(page)

    @router.post("/oauth/authorize")
    async def oauth_authorize_submit(request: Request):
        form = await read_form_body(request)
        client_id = form.get("client_id", "")
        redirect_uri = form.get("redirect_uri", "")
        state = form.get("state", "")
        code_challenge = form.get("code_challenge", "")
        code_challenge_method = form.get("code_challenge_method", "S256")
        scope = form.get("scope", "mcp:tools")
        pin = form.get("pin", "")

        if not _is_safe_redirect_uri(redirect_uri):
            raise HTTPException(status_code=400, detail="Invalid redirect_uri scheme.")
        if code_challenge and code_challenge_method != "S256":
            raise HTTPException(status_code=400, detail="Only S256 code_challenge_method is supported.")

        if pin.strip().upper() != get_login_pin():
            return HTMLResponse(
                "<h3>Invalid PIN. Check your Unigravity dashboard and go back.</h3>",
                status_code=403,
            )

        now = time.time()
        _prune_expired_auth_codes(now)
        code = secrets.token_urlsafe(24)
        AUTH_CODES[code] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
            "scope": scope,
            "expires_at": now + 300,
        }
        sep = "&" if "?" in redirect_uri else "?"
        params = {"code": code}
        if state:
            params["state"] = state
        target_url = redirect_uri + sep + urlencode(params)
        return HTMLResponse(
            content=f'<meta http-equiv="refresh" content="0;url={html.escape(target_url)}">',
            status_code=302,
            headers={"Location": target_url},
        )

    @router.post("/oauth/token")
    async def oauth_token(request: Request) -> JSONResponse:
        form = await read_form_body(request)
        grant_type = form.get("grant_type")

        if grant_type == "authorization_code":
            code = form.get("code", "")
            code_verifier = form.get("code_verifier", "")
            record = AUTH_CODES.pop(code, None)
            if not record or record["expires_at"] < time.time():
                raise HTTPException(status_code=400, detail="invalid_grant")
            req_redirect = form.get("redirect_uri", "")
            if req_redirect and record["redirect_uri"] and req_redirect != record["redirect_uri"]:
                raise HTTPException(status_code=400, detail="invalid_grant")

            if record["code_challenge"]:
                digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
                computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                if computed != record["code_challenge"]:
                    raise HTTPException(status_code=400, detail="invalid_pkce_verifier")

            access_token = secrets.token_urlsafe(32)
            refresh_token = secrets.token_urlsafe(32)
            store_token(access_token, refresh_token, record["scope"])
            return JSONResponse(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": 86400 * 30,
                    "refresh_token": refresh_token,
                    "scope": record["scope"],
                }
            )

        if grant_type == "refresh_token":
            old_refresh = form.get("refresh_token", "")
            scope = find_refresh_token(old_refresh)
            if not scope:
                raise HTTPException(status_code=400, detail="invalid_grant")
            access_token = secrets.token_urlsafe(32)
            new_refresh = secrets.token_urlsafe(32)
            store_token(access_token, new_refresh, scope)
            return JSONResponse(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": 86400 * 30,
                    "refresh_token": new_refresh,
                    "scope": scope,
                }
            )

        raise HTTPException(status_code=400, detail="unsupported_grant_type")

    return router
