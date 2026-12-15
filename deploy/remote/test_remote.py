from starlette.testclient import TestClient
from app import create_app
import pytest


def test_bad_token_fails_closed():
    with pytest.raises(ValueError):
        create_app("mcp.example.com", "")


def test_authenticated_discovery():
    token = "1" * 64
    host = "mcp.example.com"
    with TestClient(create_app(host, token), base_url="https://" + host) as client:
        assert client.get("/healthz").status_code == 204
        assert client.post("/mcp").status_code == 401
        assert client.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        assert client.post("/mcp", headers=headers | {"Origin": "https://other.example.com"},
                           json=body).status_code == 403
        assert client.post("/mcp", headers=headers | {"Host": "other.example.com"},
                           json=body).status_code == 421
        result = client.post("/mcp", headers=headers, json=body)
        assert len(result.json()["result"]["tools"]) == 43
