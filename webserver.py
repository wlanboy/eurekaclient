# webserver.py
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from config import load_settings
from eureka_client_lib import MetricsStore
from logstream import follow_log
from models import ClientConfig
from registry import ClientConflictError, ClientNotFoundError, ClientRegistry

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    registry = ClientRegistry(settings, MetricsStore())
    registry.load()
    app.state.registry = registry
    logger.info(f"Server gestartet, Eureka-Server: {', '.join(settings.eureka_server_urls)}")

    yield

    logger.info("Server wird heruntergefahren. Stoppe alle Clients...")
    # Join blockiert, deshalb im Thread, damit die Event-Loop frei bleibt
    await asyncio.to_thread(registry.stop_all)


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def get_registry(request: Request) -> ClientRegistry:
    return request.app.state.registry


@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request):
    registry: ClientRegistry | None = getattr(request.app.state, "registry", None)
    if registry is None:
        return JSONResponse({"status": "starting"}, status_code=503)
    if not registry.settings.log_dir.is_dir():
        return JSONResponse({"status": "log directory missing"}, status_code=503)
    return {"status": "ready"}


@app.get("/clients")
def list_clients(request: Request):
    return get_registry(request).list_clients()


@app.post("/clients")
def add_client(config: ClientConfig, request: Request):
    try:
        name = get_registry(request).add(config)
    except ClientConflictError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"message": f"Client {name} added."}


@app.delete("/clients/{name}")
def delete_client(name: str, request: Request):
    try:
        name = get_registry(request).delete(name)
    except ClientNotFoundError as e:
        raise HTTPException(status_code=404, detail="Client not found") from e
    except ClientConflictError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"message": f"Client {name} deleted."}


@app.post("/clients/{name}/start")
def start_client(name: str, request: Request):
    try:
        name = get_registry(request).start(name)
    except ClientNotFoundError as e:
        raise HTTPException(status_code=404, detail="Client not found") from e
    except ClientConflictError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"message": f"Client {name} gestartet."}


@app.post("/clients/{name}/stop")
def stop_client(name: str, request: Request):
    name = name.upper()
    try:
        stopped = get_registry(request).stop(name)
    except ClientConflictError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not stopped:
        return JSONResponse(
            {"message": f"Stopp für Client {name} angefordert, die Deregistrierung läuft noch."},
            status_code=202,
        )
    return {"message": f"Client {name} gestoppt."}


@app.get("/clients/{name}/logs")
def stream_logs(name: str, request: Request):
    try:
        log_path = get_registry(request).log_path(name)
    except ClientNotFoundError as e:
        raise HTTPException(status_code=404, detail="Client not found") from e
    if not log_path.exists():
        raise HTTPException(status_code=404, detail="Logfile nicht gefunden")

    tail_lines = get_registry(request).settings.log_tail_lines
    return StreamingResponse(
        follow_log(log_path, tail_lines, request.is_disconnected),
        media_type="text/plain; charset=utf-8",
    )
