#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
ENV_FILE="$BACKEND_DIR/.env"
VENV_DIR="${DARKTRACE_VENV_DIR:-$HOME/.venvs/darktrace}"
if [[ -z "${DARKTRACE_VENV_DIR:-}" && -w "$BACKEND_DIR/.venv" && -x "$BACKEND_DIR/.venv/bin/python" ]] && \
   "$BACKEND_DIR/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
    # Reuse a completed environment from earlier launcher versions.
    VENV_DIR="$BACKEND_DIR/.venv"
fi
VENV_PYTHON="$VENV_DIR/bin/python"
SETUP_LOG="$ROOT_DIR/setup.log"

printf '\n--- DarkTrace setup started %s ---\n' "$(date -Is)" >> "$SETUP_LOG"
exec > >(tee -a "$SETUP_LOG") 2>&1
trap 'status=$?; if (( status != 0 )); then printf "Setup failed at line %s (exit %s). Log: %s\n" "$LINENO" "$status" "$SETUP_LOG" >&2; fi' EXIT

step() { printf '\n\033[1;36m==> %s\033[0m\n' "$1"; }
fail() { printf '\nERROR: %s\n' "$1" >&2; exit 1; }

env_value() {
    local key="$1" default="${2:-}" value
    value="$(sed -n "s/^${key}=//p" "$ENV_FILE" | tail -n 1)"
    value="${value%$'\r'}"
    if [[ -z "$value" ]]; then printf '%s' "$default"; return; fi
    if [[ "$value" == \"*\" ]]; then value="${value:1:${#value}-2}"; fi
    if [[ "$value" == \'*\' ]]; then value="${value:1:${#value}-2}"; fi
    printf '%s' "$value"
}

stop_project() {
    step "Stopping DarkTrace app processes and local containers"
    for pair in "backend:$BACKEND_DIR/server.pid" "frontend:$FRONTEND_DIR/server.pid"; do
        local label="${pair%%:*}" pid_file="${pair#*:}" pid args
        if [[ -f "$pid_file" ]]; then
            pid="$(cat "$pid_file")"
            args="$(ps -p "$pid" -o args= 2>/dev/null || true)"
            if [[ "$label" == backend && "$args" == *"uvicorn dev_server:app"* ]] || \
               [[ "$label" == frontend && "$args" == *"vite"* ]]; then
                kill "$pid" 2>/dev/null || true
            fi
            rm -f -- "$pid_file"
        fi
    done
    docker stop darktrace-minio darktrace-mongo darktrace-postgres darktrace-tor >/dev/null 2>&1 || true
    echo "Stopped. Persistent Docker volumes were kept."
}

ensure_container() {
    local name="$1"; shift
    if docker container inspect "$name" >/dev/null 2>&1; then
        if [[ "$(docker inspect --format '{{.State.Running}}' "$name")" != true ]]; then
            docker start "$name" >/dev/null
        fi
    else
        docker run -d --name "$name" --restart unless-stopped "$@" >/dev/null \
            || fail "Docker could not start '$name'. Check Docker Engine and port availability."
    fi
}

container_running() {
    [[ "$(docker inspect --format '{{.State.Running}}' "$1" 2>/dev/null || true)" == true ]]
}

wait_tcp() {
    local host="$1" port="$2" label="$3" i
    for ((i=0; i<90; i++)); do
        if "$PYTHON" -c 'import socket,sys; s=socket.create_connection((sys.argv[1],int(sys.argv[2])),1); s.close()' "$host" "$port" >/dev/null 2>&1; then return; fi
        sleep 1
    done
    fail "Timed out waiting for $label on $host:$port."
}

wait_container_tcp() {
    local container="$1" host="$2" port="$3" label="$4" i state
    for ((i=0; i<180; i++)); do
        if "$PYTHON" -c 'import socket,sys; s=socket.create_connection((sys.argv[1],int(sys.argv[2])),1); s.close()' "$host" "$port" >/dev/null 2>&1; then return; fi
        state="$(docker inspect --format '{{.State.Status}}' "$container" 2>/dev/null || true)"
        if [[ "$state" == exited || "$state" == dead ]]; then
            printf '\n%s container stopped during startup (state: %s). Recent logs:\n' "$label" "$state" >&2
            docker logs --tail 80 "$container" 2>&1 || true
            fail "$label container exited before opening port $port."
        fi
        sleep 1
    done
    printf '\n%s container is still running but did not open port %s. Recent logs:\n' "$label" "$port" >&2
    docker logs --tail 80 "$container" 2>&1 || true
    fail "Timed out waiting for $label on $host:$port."
}

wait_container_healthy() {
    local container="$1" label="$2" i state
    for ((i=0; i<180; i++)); do
        state="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container" 2>/dev/null || true)"
        if [[ "$state" == healthy ]]; then return; fi
        if [[ "$state" == exited || "$state" == dead ]]; then
            printf '\n%s container stopped before becoming healthy. Recent logs:\n' "$label" >&2
            docker logs --tail 80 "$container" 2>&1 || true
            fail "$label container exited during startup."
        fi
        sleep 1
    done
    printf '\n%s container did not become healthy. Health details and recent logs:\n' "$label" >&2
    docker inspect --format '{{json .State.Health}}' "$container" 2>&1 || true
    docker logs --tail 80 "$container" 2>&1 || true
    fail "$label failed its health check."
}

free_local_port() {
    "$PYTHON" - "$1" <<'PY'
import socket, sys
preferred = int(sys.argv[1])
for port in range(preferred, preferred + 101):
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", port))
        print(port)
        break
    except OSError:
        pass
    finally:
        sock.close()
else:
    raise SystemExit(f"No free localhost port near {preferred}")
PY
}

update_env_port() {
    "$PYTHON" - "$ENV_FILE" "$1" "$2" <<'PY'
import re, sys
path, key, port = sys.argv[1:]
lines = open(path, encoding="utf-8-sig").read().splitlines()
prefixes = {
    "DATABASE_URL": r"(@(?:localhost|127\.0\.0\.1):)\d+(/)",
    "MONGO_URL": r"(mongodb://(?:localhost|127\.0\.0\.1):)\d+",
    "EVIDENCE_ENDPOINT": r"((?:localhost|127\.0\.0\.1):)\d+",
    "TOR_SOCKS_PROXY": r"(socks5h?://(?:localhost|127\.0\.0\.1):)\d+",
}
for i, line in enumerate(lines):
    if line.startswith(key + "="):
        value = line.split("=", 1)[1]
        value, count = re.subn(prefixes[key], lambda m: m.group(1) + port + (m.group(2) if m.lastindex == 2 else ""), value, count=1)
        if not count:
            raise SystemExit(f"Could not update {key} host port")
        lines[i] = key + "=" + value
        break
else:
    raise SystemExit(f"Missing {key} in {path}")
with open(path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
PY
    chmod 600 "$ENV_FILE"
}

update_env_value() {
    "$PYTHON" - "$ENV_FILE" "$1" "$2" <<'PY'
import sys
path, key, value = sys.argv[1:]
lines = open(path, encoding="utf-8-sig").read().splitlines()
for i, line in enumerate(lines):
    if line.startswith(key + "="):
        lines[i] = key + "=" + value
        break
else:
    lines.append(key + "=" + value)
with open(path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
PY
    chmod 600 "$ENV_FILE"
}

wait_backend() {
    local i response
    for ((i=0; i<60; i++)); do
        response="$(curl -fsS --max-time 3 http://127.0.0.1:8000/health 2>/dev/null || true)"
        if [[ ( "$response" == *'"status":"ok"'* || "$response" == *'"status": "ok"'* ) && "$response" == *'"service":"darktrace-development-api"'* || ( "$response" == *'"status": "ok"'* && "$response" == *'"service": "darktrace-development-api"'* ) ]]; then return; fi
        sleep 2
    done
    fail "API/database health did not become ready. Check backend/server-error.log."
}

if [[ "${1:-}" == "--stop" || "${1:-}" == "stop" ]]; then
    command -v docker >/dev/null 2>&1 || fail "Docker CLI is not installed."
    stop_project
    exit 0
elif [[ $# -gt 0 ]]; then
    fail "Usage: ./run_project.sh [--stop]"
fi

step "Checking required tools"
command -v docker >/dev/null 2>&1 || fail "Install Docker Engine and Docker CLI, then rerun."
command -v node >/dev/null 2>&1 || fail "Install Node.js 22.12+ and npm, then rerun."
command -v npm >/dev/null 2>&1 || fail "npm was not found; install Node.js 22.12+ with npm."

NODE_VERSION="$(node --version | sed 's/^v//')"
NODE_MAJOR="${NODE_VERSION%%.*}"
NODE_MINOR="$(cut -d. -f2 <<< "$NODE_VERSION")"
[[ "$NODE_MAJOR" =~ ^[0-9]+$ && "$NODE_MINOR" =~ ^[0-9]+$ ]] || fail "Could not parse Node.js version: $NODE_VERSION"
(( NODE_MAJOR > 22 || (NODE_MAJOR == 22 && NODE_MINOR >= 12) )) || fail "Node.js 22.12+ is required; found v$NODE_VERSION."

if command -v python3 >/dev/null 2>&1; then PYTHON="$(command -v python3)"; else fail "Install Python 3.11+ and rerun."; fi
PY_VERSION="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
PY_MAJOR="${PY_VERSION%%.*}"; PY_MINOR="${PY_VERSION#*.}"
(( PY_MAJOR == 3 && PY_MINOR >= 11 )) || fail "Python 3.11+ is required; found $PY_VERSION."
command -v curl >/dev/null 2>&1 || fail "Install curl, then rerun."

if ! docker info >/dev/null 2>&1; then
    DOCKER_CONTEXT="$(docker context show 2>&1 || true)"
    DOCKER_DETAILS="$(docker info 2>&1 || true)"
    if grep -qi "permission denied" <<< "$DOCKER_DETAILS"; then
        fail "Docker is running, but your account cannot access /var/run/docker.sock. Run 'sudo usermod -aG docker \"$USER\"', then log out and back in (or run 'newgrp docker'). Verify with 'docker info'. Do not run the full launcher with sudo."
    elif grep -qi microsoft /proc/version 2>/dev/null; then
        fail "Docker Desktop is not reachable from this WSL distro. Start Docker Desktop in Windows, enable Settings > Resources > WSL Integration for Kali, and confirm the Linux engine is running. Current context: ${DOCKER_CONTEXT:-unknown}. Docker said: ${DOCKER_DETAILS:-no details}."
    else
        fail "Docker Engine is not running or this user cannot access it. Start it with 'sudo systemctl start docker'; if the error is permission denied, add your user to the docker group and start a new login session. Current context: ${DOCKER_CONTEXT:-unknown}. Docker said: ${DOCKER_DETAILS:-no details}."
    fi
fi

MONGO_IMAGE="${DARKTRACE_MONGO_IMAGE:-mongo:7}"
MONGO_VOLUME="darktrace-mongo-data"
if [[ -z "${DARKTRACE_MONGO_IMAGE:-}" && "$(uname -m)" == x86_64 ]] && ! grep -qw avx /proc/cpuinfo; then
    MONGO_IMAGE="mongo:4.4"
    MONGO_VOLUME="darktrace-mongo-data-legacy44"
    printf '\nWARNING: This CPU does not expose AVX. Using MongoDB 4.4 for local development only. MongoDB 4.4 is end-of-life; do not use it for production or sensitive data. Enable AVX in your VM/BIOS to use MongoDB 7 instead.\n'
fi

step "Preparing local-only environment settings"
if [[ ! -f "$ENV_FILE" ]]; then
    JWT_SECRET="$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(48))')"
    INGEST_KEY="$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(48))')"
    PG_PASSWORD="$("$PYTHON" -c 'import secrets; print(secrets.token_hex(32))')"
    MINIO_SECRET="$("$PYTHON" -c 'import secrets; print(secrets.token_hex(32))')"
    cat > "$ENV_FILE" <<EOF
DATABASE_URL=postgresql://darktrace:${PG_PASSWORD}@localhost:5432/darktrace
MONGO_URL=mongodb://localhost:27017
MONGO_DB=darktrace
JWT_SECRET_KEY=${JWT_SECRET}
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
JWT_ISSUER=darktrace
CORS_ORIGINS=["http://localhost:5173"]
CRAWLER_INGEST_API_KEY=${INGEST_KEY}
EVIDENCE_ENDPOINT=localhost:9000
EVIDENCE_ACCESS_KEY=darktrace-local
EVIDENCE_SECRET_KEY=${MINIO_SECRET}
EVIDENCE_BUCKET=evidence
EVIDENCE_SECURE=false
EVIDENCE_CONSOLE_PORT=9001
TOR_SOCKS_PROXY=socks5h://127.0.0.1:9150
EOF
    chmod 600 "$ENV_FILE"
fi

# The integrated crawler uses SOCKS5 hostname resolution for onion services.
# Keep the proxy local-only; never expose this unauthenticated port externally.
if [[ -z "$(env_value TOR_SOCKS_PROXY)" ]]; then
    update_env_value TOR_SOCKS_PROXY socks5h://127.0.0.1:9150
fi

DB_CONFIG="$("$PYTHON" - "$ENV_FILE" <<'PY'
import sys
from urllib.parse import unquote, urlsplit
values = {}
for line in open(sys.argv[1], encoding="utf-8-sig"):
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.rstrip("\r\n").split("=", 1)
        values[k] = v.strip().strip('"').strip("'")
u = urlsplit(values.get("DATABASE_URL", ""))
if u.scheme not in ("postgres", "postgresql", "postgresql+asyncpg") or u.hostname not in ("localhost", "127.0.0.1") or not u.username or u.password is None or not u.path.strip("/"):
    raise SystemExit("DATABASE_URL must point to local PostgreSQL, e.g. postgresql://darktrace:password@localhost:5432/darktrace")
m = urlsplit(values.get("MONGO_URL", "mongodb://localhost:27017"))
if m.scheme != "mongodb" or m.hostname not in ("localhost", "127.0.0.1") or m.username or m.password:
    raise SystemExit("MONGO_URL must point to local MongoDB (localhost).")
endpoint = values.get("EVIDENCE_ENDPOINT", "localhost:9000")
if not __import__("re").fullmatch(r"(?:localhost|127\.0\.0\.1):\d+", endpoint):
    raise SystemExit("EVIDENCE_ENDPOINT must use localhost or 127.0.0.1 and a port.")
secret = values.get("EVIDENCE_SECRET_KEY", "")
if len(secret) < 8 or secret == "change-this-local-secret":
    raise SystemExit("Set a non-placeholder EVIDENCE_SECRET_KEY (at least 8 characters) in backend/.env.")
print(unquote(u.username)); print(unquote(u.password)); print(u.path.strip("/")); print(u.port or 5432); print(m.port or 27017); print(values.get("EVIDENCE_ACCESS_KEY", "darktrace-local")); print(secret)
PY
)" || fail "Invalid local service configuration in backend/.env."
mapfile -t DB_VALUES <<< "$DB_CONFIG"
PG_USER="${DB_VALUES[0]}"; PG_PASSWORD="${DB_VALUES[1]}"; PG_DB="${DB_VALUES[2]}"; PG_PORT="${DB_VALUES[3]}"
MONGO_PORT="${DB_VALUES[4]}"; MINIO_USER="${DB_VALUES[5]}"; MINIO_SECRET="${DB_VALUES[6]}"
MINIO_CONSOLE_PORT="$(env_value EVIDENCE_CONSOLE_PORT 9001)"

# Avoid colliding with services already listening on the host. Persist selected
# ports so later runs and the corresponding app URLs stay consistent.
if ! container_running darktrace-postgres; then
    SELECTED_PORT="$(free_local_port "$PG_PORT")"
    if [[ "$SELECTED_PORT" != "$PG_PORT" ]]; then
        echo "Port $PG_PORT is occupied; using PostgreSQL port $SELECTED_PORT."
        docker container inspect darktrace-postgres >/dev/null 2>&1 && docker rm darktrace-postgres >/dev/null
        PG_PORT="$SELECTED_PORT"; update_env_port DATABASE_URL "$PG_PORT"
    fi
fi
if ! container_running darktrace-mongo; then
    SELECTED_PORT="$(free_local_port "$MONGO_PORT")"
    if [[ "$SELECTED_PORT" != "$MONGO_PORT" ]]; then
        echo "Port $MONGO_PORT is occupied; using MongoDB port $SELECTED_PORT."
        docker container inspect darktrace-mongo >/dev/null 2>&1 && docker rm darktrace-mongo >/dev/null
        MONGO_PORT="$SELECTED_PORT"; update_env_port MONGO_URL "$MONGO_PORT"
    fi
fi
if ! container_running darktrace-minio; then
    MINIO_API_PORT="$(env_value EVIDENCE_ENDPOINT localhost:9000 | cut -d: -f2)"
    SELECTED_PORT="$(free_local_port "$MINIO_API_PORT")"
    if [[ "$SELECTED_PORT" != "$MINIO_API_PORT" ]]; then
        echo "Port $MINIO_API_PORT is occupied; using RustFS API port $SELECTED_PORT."
        docker container inspect darktrace-minio >/dev/null 2>&1 && docker rm darktrace-minio >/dev/null
        update_env_port EVIDENCE_ENDPOINT "$SELECTED_PORT"
    fi
    SELECTED_PORT="$(free_local_port "$MINIO_CONSOLE_PORT")"
    if [[ "$SELECTED_PORT" != "$MINIO_CONSOLE_PORT" ]]; then
        echo "Port $MINIO_CONSOLE_PORT is occupied; using RustFS console port $SELECTED_PORT."
        docker container inspect darktrace-minio >/dev/null 2>&1 && docker rm darktrace-minio >/dev/null
        MINIO_CONSOLE_PORT="$SELECTED_PORT"; update_env_value EVIDENCE_CONSOLE_PORT "$MINIO_CONSOLE_PORT"
    fi
fi
if docker container inspect darktrace-tor >/dev/null 2>&1 && ! container_running darktrace-tor; then
    # Recreate stopped proxies so a changed host port in backend/.env is honored.
    docker rm darktrace-tor >/dev/null
fi
if docker container inspect darktrace-tor >/dev/null 2>&1; then
    EXISTING_TOR_HEALTH="$(docker inspect --format '{{json .Config.Healthcheck.Test}}' darktrace-tor 2>/dev/null || true)"
    if [[ "$EXISTING_TOR_HEALTH" != *"check.torproject.org/api/ip"* ]]; then
        echo "Replacing the Tor proxy container's nonfunctional default health check."
        docker rm -f darktrace-tor >/dev/null
    fi
fi
if ! container_running darktrace-tor; then
    TOR_PROXY_URL="$(env_value TOR_SOCKS_PROXY socks5h://127.0.0.1:9150)"
    if [[ ! "$TOR_PROXY_URL" =~ ^socks5h?://(localhost|127\.0\.0\.1):[0-9]+$ ]]; then
        fail "TOR_SOCKS_PROXY must be a localhost SOCKS URL, e.g. socks5h://127.0.0.1:9150."
    fi
    TOR_PORT="${TOR_PROXY_URL##*:}"
    SELECTED_PORT="$(free_local_port "$TOR_PORT")"
    if [[ "$SELECTED_PORT" != "$TOR_PORT" ]]; then
        echo "Tor SOCKS port $TOR_PORT is occupied; using port $SELECTED_PORT."
        update_env_port TOR_SOCKS_PROXY "$SELECTED_PORT"
    fi
fi

step "Starting PostgreSQL, MongoDB, RustFS, and Tor proxy containers"
MINIO_API_PORT="$(env_value EVIDENCE_ENDPOINT localhost:9000 | cut -d: -f2)"
OBJECT_STORE_IMAGE="rustfs/rustfs:latest"
OBJECT_STORE_VOLUME="darktrace-evidence-rustfs-data"
if docker container inspect darktrace-minio >/dev/null 2>&1 && ! container_running darktrace-minio; then
    EXISTING_STORE_IMAGE="$(docker inspect --format '{{.Config.Image}}' darktrace-minio 2>/dev/null || true)"
    if [[ "$EXISTING_STORE_IMAGE" != "$OBJECT_STORE_IMAGE" ]]; then
        docker rm -f darktrace-minio >/dev/null
    fi
fi
if docker container inspect darktrace-mongo >/dev/null 2>&1 && ! container_running darktrace-mongo; then
    EXISTING_MONGO_IMAGE="$(docker inspect --format '{{.Config.Image}}' darktrace-mongo 2>/dev/null || true)"
    if [[ "$EXISTING_MONGO_IMAGE" != "$MONGO_IMAGE" ]]; then
        docker rm -f darktrace-mongo >/dev/null
    fi
fi
ensure_container darktrace-postgres -e "POSTGRES_USER=$PG_USER" -e "POSTGRES_PASSWORD=$PG_PASSWORD" -e "POSTGRES_DB=$PG_DB" -p "127.0.0.1:${PG_PORT}:5432" -v darktrace-postgres-data:/var/lib/postgresql/data postgres:16
ensure_container darktrace-mongo -p "127.0.0.1:${MONGO_PORT}:27017" -v "${MONGO_VOLUME}:/data/db" "$MONGO_IMAGE"
ensure_container darktrace-minio -e "RUSTFS_ACCESS_KEY=$MINIO_USER" -e "RUSTFS_SECRET_KEY=$MINIO_SECRET" -e RUSTFS_ADDRESS=:9000 -e RUSTFS_CONSOLE_ADDRESS=:9001 -e RUSTFS_CONSOLE_ENABLE=true -p "127.0.0.1:${MINIO_API_PORT}:9000" -p "127.0.0.1:${MINIO_CONSOLE_PORT}:9001" -v "${OBJECT_STORE_VOLUME}:/data" "$OBJECT_STORE_IMAGE" /data
TOR_PROXY_URL="$(env_value TOR_SOCKS_PROXY socks5h://127.0.0.1:9150)"
TOR_PORT="${TOR_PROXY_URL##*:}"
TOR_HEALTH_CMD="curl --fail --silent --show-error --socks5-hostname localhost:9150 --max-time 25 https://check.torproject.org/api/ip >/dev/null"
ensure_container darktrace-tor --health-cmd "$TOR_HEALTH_CMD" --health-interval 30s --health-timeout 30s --health-start-period 90s --health-retries 3 -p "127.0.0.1:${TOR_PORT}:9150" peterdavehello/tor-socks-proxy:latest
wait_container_tcp darktrace-postgres 127.0.0.1 "$PG_PORT" PostgreSQL
wait_container_tcp darktrace-mongo 127.0.0.1 "$MONGO_PORT" MongoDB
wait_container_tcp darktrace-minio 127.0.0.1 "$MINIO_API_PORT" RustFS
wait_container_tcp darktrace-tor 127.0.0.1 "$TOR_PORT" Tor-SOCKS
wait_container_healthy darktrace-tor Tor-SOCKS

step "Installing backend and crawler Python packages"
mkdir -p "$(dirname "$VENV_DIR")"
if [[ ! -x "$VENV_PYTHON" ]]; then "$PYTHON" -m venv "$VENV_DIR"; fi
if ! "$VENV_PYTHON" -m pip --version >/dev/null 2>&1; then
    "$VENV_PYTHON" -m ensurepip --upgrade >/dev/null 2>&1 || true
fi
if ! "$VENV_PYTHON" -m pip --version >/dev/null 2>&1; then
    fail "This Python installation is missing pip/ensurepip for virtual environments. On Kali/Debian run: sudo apt update && sudo apt install -y python3-venv. Then remove the broken generated environment with: rm -rf '$VENV_DIR', and rerun this script."
fi
echo "Installing packages into $VENV_DIR (verbose output enabled; package extraction may take a few minutes)."
PIP_INSTALL_STARTED=$SECONDS
PIP_PROGRESS_BAR=on "$VENV_PYTHON" -m pip install --disable-pip-version-check --progress-bar on --verbose -r "$BACKEND_DIR/requirements-dev.txt" &
PIP_INSTALL_PID=$!
while kill -0 "$PIP_INSTALL_PID" 2>/dev/null; do
    sleep 15
    if kill -0 "$PIP_INSTALL_PID" 2>/dev/null; then
        echo "Python package installation is still running ($((SECONDS - PIP_INSTALL_STARTED)) seconds elapsed)."
    fi
done
if ! wait "$PIP_INSTALL_PID"; then fail "Python package installation failed. See setup.log for pip's error output."; fi

step "Installing frontend packages"
pushd "$FRONTEND_DIR" >/dev/null
npm ci
popd >/dev/null

step "Starting the API and initializing schemas"
API_HEALTH="$(curl -fsS --max-time 3 http://127.0.0.1:8000/health 2>/dev/null || true)"
if [[ -z "$API_HEALTH" ]]; then
    pushd "$BACKEND_DIR" >/dev/null
    nohup "$VENV_PYTHON" -m uvicorn dev_server:app --host 127.0.0.1 --port 8000 >server.log 2>server-error.log &
    echo $! > "$BACKEND_DIR/server.pid"
    popd >/dev/null
    wait_backend
elif [[ ( "$API_HEALTH" != *'"status":"ok"'* && "$API_HEALTH" != *'"status": "ok"'* ) || ( "$API_HEALTH" != *'"service":"darktrace-development-api"'* && "$API_HEALTH" != *'"service": "darktrace-development-api"'* ) ]]; then
    fail "Port 8000 is serving a different or unhealthy API. Stop that service, then rerun setup."
fi

step "Checking the initial administrator account"
pushd "$BACKEND_DIR" >/dev/null
"$VENV_PYTHON" provision_admin.py --if-missing
popd >/dev/null

step "Starting the frontend"
FRONTEND_HTML="$(curl -fsS --max-time 3 http://127.0.0.1:5173 2>/dev/null || true)"
if [[ -n "$FRONTEND_HTML" && "$FRONTEND_HTML" != *'<title>DarkTrace — Threat Intelligence Platform</title>'* ]]; then
    fail "Port 5173 is serving a different website. Stop that service, then rerun setup."
fi
if [[ -z "$FRONTEND_HTML" ]]; then
    pushd "$FRONTEND_DIR" >/dev/null
    nohup node node_modules/vite/bin/vite.js --host 127.0.0.1 >server.log 2>server-error.log &
    echo $! > "$FRONTEND_DIR/server.pid"
    popd >/dev/null
    for _ in $(seq 1 60); do
        if curl -fsS --max-time 2 http://127.0.0.1:5173 >/dev/null 2>&1; then break; fi
        sleep 1
    done
    curl -fsS --max-time 2 http://127.0.0.1:5173 >/dev/null 2>&1 || fail "Frontend did not become ready. Check frontend/server-error.log."
fi

printf '\n\033[1;32mDarkTrace is running:\033[0m\n'
printf '  Frontend: http://localhost:5173\n  Backend:  http://localhost:8000/docs\n  Object store console: http://localhost:%s\n  Tor SOCKS: %s\n' "$MINIO_CONSOLE_PORT" "$(env_value TOR_SOCKS_PROXY socks5h://127.0.0.1:9150)"
printf 'Stop app processes and containers with: ./run_project.sh --stop (Docker volumes are kept).\n'
