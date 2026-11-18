# Eureka client for services without their own Eureka client

This project gives you a migration path away from Spring Eureka. Your own microservices no longer need to embed a Eureka client, but consumers may still look them up in Eureka. In a cloud native setup the services sit behind one or more load balancers, so this client registers each service with the load balancer address as its target URL.

A Spring Boot version of the same idea lives at https://github.com/wlanboy/eurekaclientjava.

## Components

| File | Purpose |
| --- | --- |
| `client.py` | Registers every service in `services.json` and keeps the registrations alive |
| `client_with_metrics.py` | Same as `client.py`, plus a Prometheus endpoint (`metrics_exporter.py`) |
| `webserver.py` | Web UI and REST API to add, start, stop and delete clients at runtime |
| `eureka_client_lib.py` | Eureka REST calls, failover across servers, lifecycle with retries |
| `config.py` | Web server settings from environment variables |
| `registry.py` | Client state, persistence to `services.json` and lifecycle threads |
| `logstream.py` | Log streaming for the web UI |
| `models.py` | Validation of client configurations |
| `accesslogs/` | Dummy Eureka server that logs who still calls it, see [accesslogs/readme.md](accesslogs/readme.md) |

A Eureka server for local testing: https://github.com/wlanboy/ServiceRegistry

## Development

```bash
uv sync
uv run ruff check .
uv run pyright .
uv run pytest
```

`requirements.txt` is only used by the Docker build. After changing dependencies, regenerate it:

```bash
uv export --format requirements-txt --no-hashes --no-dev --no-emit-project -o requirements.txt
```

## Eureka servers and failover

`EUREKA_SERVER_URL` takes one URL or a comma-separated list. Both `http://host:8761/eureka` and `http://host:8761/eureka/apps/` are accepted. Every request goes to the first server that is reachable. On a connection error, a timeout or a 5xx response, the next server in the list is tried. Each request has a timeout (3 s connect, 10 s read).

The web server reads the list in this order:

1. `EUREKA_SERVER_URL`, if set
2. `eureka_server.json` (`{"servers": [...]}`), path configurable via `EUREKA_SERVERS_FILE`
3. `http://localhost:8761/eureka/apps/`

`client.py` and `client_with_metrics.py` only read `EUREKA_SERVER_URL`.

## Behaviour when Eureka is down

A client does not stop on errors. If registration or heartbeats fail, it waits 5, 10, 20, 40 and then 60 seconds between attempts and registers again once a server answers. A heartbeat that returns 404 triggers an immediate re-registration. The client only stops when you stop it or shut the process down, and it deregisters on the way out if it was ever registered.

## Command line client

```bash
export EUREKA_SERVER_URL="http://gmk:8761/eureka,http://nuc:8761/eureka"
uv run client.py
```

With metrics:

```bash
export EUREKA_SERVER_URL="http://gmk:8761/eureka"
export METRICS_SERVER_HOST="0.0.0.0"
export METRICS_SERVER_PORT="9090"
uv run client_with_metrics.py
```

## Web UI

```bash
uv run uvicorn webserver:app --reload
```

With a local `.env` file (copy `.env-example`):

```bash
uv run --env-file .env uvicorn webserver:app --reload
```

![Web UI](screenshots/serviceclients.png)

### Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `EUREKA_SERVER_URL` | unset | Eureka servers, comma-separated, in failover order |
| `EUREKA_SERVERS_FILE` | `eureka_server.json` | Server list used when `EUREKA_SERVER_URL` is unset |
| `SERVICES_FILE` | `services.json` | Managed clients. The web UI writes this file |
| `LOG_DIR` | `logs` | One log file per client |
| `LOG_MAX_BYTES` | `5242880` | Size at which a client log file is rotated |
| `LOG_BACKUP_COUNT` | `3` | Rotated log files kept per client |
| `LOG_TAIL_LINES` | `200` | Lines shown from the existing log when "Show Logs" opens |
| `STOP_TIMEOUT` | `15` | Seconds that stop and shutdown wait for deregistration |

All variables with comments are in [.env-example](.env-example).

### API

| Method and path | Description |
| --- | --- |
| `GET /clients` | List clients with their running state |
| `POST /clients` | Add a client (JSON as in `services.json`) |
| `DELETE /clients/{name}` | Delete a stopped client |
| `POST /clients/{name}/start` | Start registration and heartbeats |
| `POST /clients/{name}/stop` | Stop and deregister. Returns `202` if deregistration is still running after `STOP_TIMEOUT` |
| `GET /clients/{name}/logs` | Stream the client log: the last `LOG_TAIL_LINES` lines, then new lines as they arrive |
| `GET /healthz` | Liveness |
| `GET /readyz` | Readiness: configuration loaded and log directory present |

### Client configuration

| Field | Required | Rules |
| --- | --- | --- |
| `serviceName` | yes | Letters, digits, `-` and `_`, up to 64 characters. Stored in upper case |
| `hostName` | yes | Host name or IP address of the load balancer |
| `httpPort`, `securePort` | yes | 1 to 65535 |
| `healthEndpointPath`, `infoEndpointPath` | yes | Must start with `/` |
| `dataCenterInfoName` | yes | Usually `MyOwn` |
| `sslPreferred` | no | `true` registers the HTTPS URLs and enables the secure port. Default `false` |
| `leaseInfo` | no | `renewalIntervalInSecs` (default 30) and `durationInSecs` (default 90) |

On startup, the web UI skips invalid entries in `services.json` and logs them.

### Security

The API has no authentication. Anyone who can reach the port can register services in your Eureka. Only run the web UI in a trusted network or behind a proxy that handles authentication.

## Docker

```bash
docker build -t eurekaclient:latest .
docker build -t eurekaclientweb:latest . -f Dockerfile.Web
```

The command line client:

```bash
docker run --rm \
  --name eurekaclient \
  --network host \
  -e EUREKA_SERVER_URL="http://gmk.lan:8761/eureka" \
  -v $(pwd)/services.json:/app/services.json:ro \
  eurekaclient:latest
```

The web UI listens on port 5000 and runs as UID 1000. It writes `services.json`, so that file must be writable for UID 1000:

```bash
docker run --rm \
  --name eurekaclientweb \
  --network host \
  -v $(pwd)/services.json:/app/services.json \
  -v $(pwd)/eureka_server.json:/app/eureka_server.json:ro \
  eurekaclientweb:latest
```

Inside the container, the web UI writes client logs to `/app/logs`. Mount a volume there to keep them across restarts.
