# DevMind AI Backend

The backend provides the FastAPI application foundation, environment-based
settings, an asynchronous SQLAlchemy database layer, Alembic migrations,
Argon2-backed user authentication, authenticated AI chat backed by an
OpenAI-compatible provider, GitHub OAuth/repository access, and a Docker
Compose PostgreSQL development environment.

## Requirements

- Python 3.12+
- PostgreSQL 16+, or Docker with Docker Compose

## Local setup (PowerShell)

From the `backend` directory:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Set `DATABASE_URL` in `.env` to an available PostgreSQL database. Set `JWT_SECRET_KEY` to a random secret of at least 32 characters in every
environment (generate one with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`). Keep the
same value across all application workers and instances. GitHub OAuth state
uses this key; an unset or changing key breaks an in-progress OAuth flow.
Production also requires this setting.
Then apply migrations and start the API:

```powershell
alembic upgrade head
uvicorn app.main:app --reload
```

The service is available at `http://localhost:8000`; OpenAPI documentation is
available at `http://localhost:8000/docs`. `GET /health` is a liveness check and
does not require a database connection. `GET /health/ready` checks PostgreSQL
connectivity and returns `503 Service Unavailable` if the database cannot be
queried.

## Authentication

Apply the database migration before using auth endpoints. Register with a
validated email and a password of 12-128 characters, then log in to receive a
short-lived JWT access token. Passwords are stored only as Argon2 hashes.

- `POST /api/v1/auth/register` — create an account (`201 Created`).
- `POST /api/v1/auth/login` — exchange credentials for a bearer token.
- `GET /api/v1/users/me` — retrieve the authenticated user's profile.

Example registration request:

```json
{
  "email": "developer@example.com",
  "password": "Correct Horse Battery 42!"
}
```

Example login request:

```json
{
  "email": "developer@example.com",
  "password": "Correct Horse Battery 42!"
}
```

In Swagger UI at `/docs`, execute the login endpoint and copy its
`access_token`. Click **Authorize** and paste the token value; Swagger UI adds
the Bearer prefix automatically. Then execute `GET /api/v1/users/me`.

## AI chat

The AI integration uses the OpenAI-compatible Chat Completions API. Configure
the provider in `.env`; credentials are never included in API responses:

```dotenv
AI_PROVIDER=openai_compatible
AI_API_KEY=your-provider-key
AI_BASE_URL=https://api.openai.com/v1
AI_MODEL=your-model-name
AI_TIMEOUT_SECONDS=30
```

For a compatible provider, set `AI_BASE_URL` to its API base URL and use the
provider's model identifier. If the provider, key, or model is missing, chat
endpoints return `503 Service Unavailable` with setup guidance; they do not
fabricate an answer.

- `POST /api/v1/chat` — send a chat message; optionally include a
  `conversation_id` to continue a conversation.
- `POST /api/v1/chat/explain-code` — explain code using `code` and optional
  `language`.
- `POST /api/v1/chat/generate-code` — generate code from a `message`.
- `POST /api/v1/chat/debug-code` — analyze `code`, with optional `instructions`
  and `language`.
- `GET /api/v1/chat/history/{conversation_id}` — retrieve conversation messages
  owned by the authenticated user; optional `limit` defaults to 50 (maximum
  100).

All chat and history endpoints require the bearer token. Conversation data is
stored in PostgreSQL and scoped to its owner. Provider timeouts return `504`,
rate limits return `429`, and provider availability/configuration errors return
`503`.

The migration `20261221_0003` adds conversations and messages. Apply it with
`alembic upgrade head` before starting the API.

## GitHub integration

Create a **GitHub OAuth App** in GitHub **Settings → Developer settings →
OAuth Apps**. Set its Authorization callback URL to the exact value configured
as `GITHUB_REDIRECT_URI` (local default:
`http://localhost:8000/api/v1/github/callback`). Copy the OAuth App client ID
and client secret into the backend `.env`:

```dotenv
JWT_SECRET_KEY=generate-a-stable-secret
GITHUB_CLIENT_ID=your-oauth-app-client-id
GITHUB_CLIENT_SECRET=your-oauth-app-client-secret
GITHUB_REDIRECT_URI=http://localhost:8000/api/v1/github/callback
GITHUB_TOKEN_ENCRYPTION_KEY=generate-a-fernet-key
GITHUB_API_BASE_URL=https://api.github.com
GITHUB_TIMEOUT_SECONDS=15
```

Generate `GITHUB_TOKEN_ENCRYPTION_KEY` with (requires the backend requirements
to be installed):

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep the encryption key stable and back it up securely; changing or losing it
prevents decryption of stored GitHub credentials. Never commit OAuth secrets or
the encryption key. The OAuth flow requests `read:user repo` so the user can
read their identity and repositories, including private repositories. GitHub
OAuth Apps use the `repo` scope to access private repository contents; users
should only authorize accounts where that access is acceptable.

All GitHub APIs require a DevMind bearer token:

- `POST /api/v1/github/connect` — returns the GitHub authorization URL and
  signed, time-limited OAuth state.
- `GET /api/v1/github/callback?code=...&state=...` — validates state, exchanges
  the one-time authorization code, and stores encrypted credentials. The
  response never includes credentials.
- `GET /api/v1/github/repositories` — lists and stores up to 1,000 accessible
  repository records for the connected user.
- `GET /api/v1/repositories/{repository_id}` — reads metadata for a repository
  owned by the authenticated user.
- `GET /api/v1/repositories/{repository_id}/tree` — lists supported source
  files and README files (maximum 5,000 tree entries and 20 MiB of supported
  source).
- `GET /api/v1/repositories/{repository_id}/files/content?path=src/main.py` —
  reads a supported UTF-8 source file or README.md (maximum 512 KiB).
- `GET /api/v1/repositories/{repository_id}/readme` — reads the repository
  README.
- `POST /api/v1/repositories/{repository_id}/analyze` — analyzes the repository
  with the configured OpenAI-compatible AI provider. An optional
  `{"max_files": 25}` request body controls the maximum number of files sent
  for analysis (1–50). The analyzer prioritizes README, application source
  files, then dependency manifests. It sends
  at most 24 KiB of complete UTF-8 file content, limits individual files to
  8 KiB, and enforces a 32 KiB serialized request-body budget including
  prompts, schema, paths, and metadata. The response includes a summary,
  detected technologies, categorized findings, recommendations, score, and
  analyzed/omitted file counts plus omitted paths. If the provider rejects an
  otherwise bounded request with HTTP 413, the analyzer retries once with a
  smaller set of whole files. It never truncates source files. AI findings are
  suggestions based on supplied repository evidence, not guaranteed
  static-analysis results.
- `POST /api/v1/repositories/{repository_id}/fix-code` — accepts a selected
  finding and supported source-file path, then returns the fetched original
  code, a validated AI-suggested replacement, and an explanation. It also
  resolves and reads up to four supported local imports (up to 8 KiB each and
  12 KiB total) so the suggestion can be checked against actual dependency
  definitions. `related_files` and `omitted_related_files` identify the
  dependency context fetched or excluded by these limits. `context_warnings`
  reports unresolved imports and dependency files that could not be fetched or
  decoded, so missing context is not treated as verified. The target source
  file is limited to 16 KiB and the serialized AI request to 48 KiB. This API
  only prepares a suggestion; it never writes to GitHub or commits/pushes code.
- `POST /api/v1/repositories/{repository_id}/fix-code/preview` — creates a
  30-minute, user-owned preview with a unified diff, added/removed lines, and
  the source-file SHA used to generate it. Previewing never writes to GitHub.
- `POST /api/v1/repositories/{repository_id}/fix-code/previews/{preview_id}/approve`
  — explicitly approves a pending preview and requires a commit message. It
  re-fetches the source and rejects stale previews before using GitHub's
  Contents API with the latest file SHA and the exact branch recorded in the
  preview.
  Successful previews are single-use; no commit or push occurs before this
  separate authenticated approval action.
- `DELETE /api/v1/github/disconnect` — removes local connection and repository
  records, and reports whether GitHub token revocation succeeded.

Supported source extensions are Python, Java, JavaScript/JSX, TypeScript/TSX,
HTML, CSS, and SQL. A bounded allowlist of common dependency manifests (such as
`requirements.txt`, `pyproject.toml`, `package.json`, and `go.mod`) is also
available to repository analysis. Binary, unsupported, oversized, and unsafe
paths are rejected. Repository contents and dependencies are read only; code is
never executed and packages are never installed. Analysis requires the AI
configuration described above and uses its configured timeout. If a GitHub
OAuth App is configured to issue expiring tokens, expired tokens are refreshed
when a refresh token is available; otherwise reconnect the account.

Migration `20261221_0004` creates GitHub connections and per-user repositories;
`20261226_0005` adds stored code-fix previews and approval state. Apply
`alembic upgrade head` before using GitHub endpoints.

## Docker Compose

### Local development

From the `backend` directory, copy `.env.example` to `.env`, then run:

```powershell
docker compose --env-file .env up --build
```

This development Compose file starts PostgreSQL and the backend, binds both
ports to loopback only (`127.0.0.1`), applies migrations, and starts Uvicorn.
The development database credentials in `.env.example` are for local use only
and must never be reused on a public host. Stop the services with `Ctrl+C`, or
run `docker compose --env-file .env down`. Persistent database data is stored
in the `postgres_data` volume.

### Production deployment

Do not use the development Compose file as a public deployment configuration.
Use `docker-compose.prod.yml` together with a secret manager or deployment
platform environment settings. It starts only the API; it does not publish an
API host port or start a database container. The API is attached to two
pre-created, private Docker networks:

- `REVERSE_PROXY_NETWORK`: shared with a trusted TLS-terminating reverse proxy.
  Configure the proxy to send HTTPS frontend/API traffic to the backend service
  on port 8000. Do not publish port 8000 or allow public ingress directly to
  the container. Assign the proxy a stable IPv4 address on this network and
  set `FORWARDED_ALLOW_IPS` to that one address. Production startup rejects
  wildcards, CIDRs, multiple addresses, and non-IPv4 values.
- `DATABASE_NETWORK`: shared only with the production PostgreSQL service.
  Configure `DATABASE_URL` with that private database hostname. Do not publish
  PostgreSQL to the public host/network.

Create and secure these networks and the reverse proxy/database services before
starting the API. Set `REVERSE_PROXY_NETWORK` and `DATABASE_NETWORK` to their
actual network names. Configure, at minimum, `DATABASE_URL`, `CORS_ORIGINS`
(JSON array of exact HTTPS frontend origins), `JWT_SECRET_KEY`,
`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_REDIRECT_URI`,
`GITHUB_FRONTEND_CALLBACK_URL`, and `GITHUB_TOKEN_ENCRYPTION_KEY`. Production
settings reject missing database credentials, JWT/GitHub secrets, non-HTTPS
origins and integration URLs. Also set `FORWARDED_ALLOW_IPS` to the exact
reverse-proxy IPv4 address on `REVERSE_PROXY_NETWORK`. Never put real values
in committed Compose files or `.env.example`; inject them through deployment
secrets.

The production Compose file intentionally does not run Alembic on API startup.
Apply migrations as a controlled release step using the same production
configuration, after a backup and a reviewed rollback/recovery plan. Do not
run the production migration command against the local integration-test
database. For example, with a deployment-provided environment file:

```powershell
docker compose --env-file .env.production -f docker-compose.prod.yml run --rm backend alembic upgrade head
docker compose --env-file .env.production -f docker-compose.prod.yml up -d --build
```

Do not commit `.env.production`; prefer a platform secret manager over a
long-lived file where available.

TLS must terminate at the trusted reverse proxy; the backend container speaks
plain HTTP only on the private proxy network. Restrict that network to the
proxy and API, enable HTTPS at the edge, and configure proxy forwarding headers
only when requests come from the trusted proxy. Production starts Uvicorn with
`--proxy-headers` enabled and `--forwarded-allow-ips` restricted to the
configured single proxy address; it does not trust all sources.

#### Create and verify private Docker networks

Run these commands on the production Docker host before starting the proxy,
database, or API. Select unused private subnets that do not overlap with host,
cloud, VPN, or existing Docker networks. The `--internal` networks isolate
container-to-container traffic from external routing; attach the reverse proxy
to its separate ingress network as well, and attach the database only to its
private database network.

```sh
docker network create --driver bridge --internal --subnet 172.30.40.0/24 devmind-proxy-private
docker network create --driver bridge --internal --subnet 172.30.41.0/24 devmind-database-private
```

Attach the proxy to the proxy network with the stable address configured as
`FORWARDED_ALLOW_IPS`. Use the actual proxy container name and make sure the
address is unused:

```sh
docker network connect --ip 172.30.40.2 devmind-proxy-private <trusted-proxy-container>
```

Set `REVERSE_PROXY_NETWORK=devmind-proxy-private`,
`DATABASE_NETWORK=devmind-database-private`, and
`FORWARDED_ALLOW_IPS=172.30.40.2` in the deployment environment. Attach the
PostgreSQL container/service only to `devmind-database-private`; do not publish
its port. The API Compose service joins both networks but declares no host
ports. Do not attach unrelated containers or public-facing services to either
network.

After the proxy, database, and API are running, verify the membership and port
bindings. The listed members must be exactly the trusted proxy plus API on the
proxy network, and database plus API on the database network (allow only
explicitly approved monitoring members if separately reviewed):

```sh
docker network inspect devmind-proxy-private --format '{{range $id, $c := .Containers}}{{println $c.Name $c.IPv4Address}}{{end}}'
docker network inspect devmind-database-private --format '{{range $id, $c := .Containers}}{{println $c.Name $c.IPv4Address}}{{end}}'
docker inspect <api-container> --format '{{json .NetworkSettings.Ports}}'
docker inspect <database-container> --format '{{json .NetworkSettings.Ports}}'
docker port <api-container>
docker port <database-container>
```

The port inspection must show no host bindings for API `8000/tcp` or database
`5432/tcp`, and `docker port` must print no mappings for either container.
Confirm the API container is on only the two expected private networks:

```sh
docker inspect <api-container> --format '{{range $name, $network := .NetworkSettings.Networks}}{{println $name $network.IPAddress}}{{end}}'
```

On a Linux Docker host using UFW, inspect host firewall policy and listeners:

```sh
sudo ufw status verbose
sudo ss -lntp
```

There must be no public allow rule or host listener for ports 8000 or 5432.
Expose only the reverse proxy's intended TLS ports (normally 443, and 80 only
if needed for HTTPS redirection/certificate validation). Also verify the cloud
security group, network ACL, or provider firewall denies public ingress to
8000/5432; host UFW and Docker network inspection do not verify cloud firewall
rules. Repeat these checks after deployment or network changes.

## Tests

From the `backend` directory:

```powershell
python -m pytest
```

The migrations create users, conversations, messages, GitHub connections, and
user-owned repositories.
