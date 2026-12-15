# Optional remote MCP preview

This experimental deployment is separate from the 0.5.0 stdio command. It serves one
Garmin account to clients that support Streamable HTTP and custom Authorization headers.
Anyone holding the MCP token can read that account's data and trigger file downloads on the
server. Use a private test host first. OAuth and multi-user isolation are outside this preview.

## Install on a Linux host

1. Install Docker Engine with Compose. Point a DNS name you control at the host.
   Allow inbound TCP ports 80 and 443 for Caddy and certificate issuance. Keep port 8000 private.
2. As a non-root user, place your Garmin Personal API key in
   `~/.config/garmin/connect-personal-api-key` on that host. Keep both secrets outside the checkout.
3. From the repository root, run the following in a shell, replacing the example hostname.
   Generate the MCP token once. The command refuses to overwrite an existing token.

```sh
cd deploy/remote
export MCP_HOST=mcp.example.com
export MCP_UID="$(id -u)" MCP_GID="$(id -g)"
umask 077
chmod 600 "$HOME/.config/garmin/connect-personal-api-key"
(set -C; openssl rand -hex 32 > "$HOME/.config/garmin/mcp-remote-token")
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

The container runs as your numeric UID and GID to read the mounted secrets. Export the
same three variables in each new shell before using Compose. The internal health check
tests HTTP availability only. After Caddy obtains a certificate, verify authentication.

```sh
curl -sS -o /dev/null -w '%{http_code}\n' "https://$MCP_HOST/mcp"
```

Expect HTTP 401. Configure your client with the URL `https://<your-host>/mcp` and the
header `Authorization: Bearer <contents of mcp-remote-token>` using its secret storage.
Never give the client your Garmin API key. Verify tool discovery before requesting personal
data. Clients that require OAuth cannot use this deployment directly.

## Operations

Downloads, token caches and personal bests live in temporary container storage. Download
paths refer to the container. Restarting clears temporary files. Caddy retains certificates
in a named volume. To rotate access, replace the MCP token file with a fresh 64-character
random hex value, run `docker compose up -d --force-recreate garmin proxy`, and update the
client. Use `docker compose down` to stop the service.

Run `uv run --frozen pytest -q deploy/remote/test_remote.py` from the repository root
to check the in-process HTTP application. Docker networking and certificate issuance require
a separate deployment test.
