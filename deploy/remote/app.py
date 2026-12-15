"""Experimental single-account deployment. Keep behind the HTTPS proxy."""
import os
from pathlib import Path
import secrets

from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import Response

from garmin_mcp.server import mcp


def create_app(host, token):
    if not host or "*" in host or "/" in host or not host.isascii():
        raise ValueError("Set MCP_HOST to the public DNS hostname.")
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("Use a separate 32-byte random hexadecimal MCP token.")
    expected = b"Bearer " + token.encode()
    inner = mcp.streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[host], allowed_origins=["https://" + host]
        ),
    )

    async def app(scope, receive, send):
        if scope["type"] == "http":
            if scope["path"] == "/healthz":
                return await Response(status_code=204)(scope, receive, send)
            values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
            if len(values) != 1 or not secrets.compare_digest(values[0], expected):
                return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                    scope, receive, send
                )
        await inner(scope, receive, send)

    return app


def factory():
    os.environ["GARMIN_PERSONAL_API_KEY"] = Path("/run/secrets/garmin").read_text().strip()
    return create_app(os.environ["MCP_HOST"], Path("/run/secrets/mcp").read_text().strip())
