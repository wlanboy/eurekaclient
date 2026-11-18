# registry.py
"""Verwaltung der Clients: Konfiguration, Persistenz und Lifecycle-Threads."""
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from config import Settings
from eureka_client_lib import MetricsStore, eureka_lifecycle
from models import ClientConfig

logger = logging.getLogger(__name__)

Lifecycle = Callable[..., None]


class ClientNotFoundError(Exception):
    pass


class ClientConflictError(Exception):
    pass


class ClientRegistry:
    """Thread-sichere Registry. Alle Zugriffe auf die internen Dicts laufen über self._lock."""

    def __init__(self, settings: Settings, metrics_store: MetricsStore, lifecycle: Lifecycle = eureka_lifecycle) -> None:
        self.settings = settings
        self.metrics_store = metrics_store
        self._lifecycle = lifecycle
        self._lock = threading.Lock()
        self._clients: dict[str, ClientConfig] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._stop_events: dict[str, threading.Event] = {}

    # --- Persistenz ---

    def load(self) -> None:
        path = self.settings.services_file
        if not path.exists():
            logger.info(f"{path} nicht gefunden, starte ohne Clients.")
            return
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            logger.error(f"Fehler beim Laden von {path}: {e}")
            return
        if not isinstance(raw, list):
            logger.error(f"{path} muss eine JSON-Liste enthalten.")
            return

        with self._lock:
            for entry in raw:
                try:
                    config = ClientConfig.model_validate(entry)
                except ValidationError as e:
                    logger.error(f"Ungültiger Eintrag in {path} wird übersprungen: {e}")
                    continue
                name = config.serviceName.upper()
                self._clients[name] = config
                self.metrics_store.set_service_registered_status(name, 0)
        logger.info(f"{len(self._clients)} Clients aus {path} geladen.")

    def _save_locked(self) -> None:
        """Speichert die Clients. Aufruf nur mit gehaltenem Lock.

        Zuerst atomar über eine temporäre Datei. Das geht nicht, wenn die Datei einzeln per
        Bind-Mount eingehängt ist oder das Verzeichnis nicht beschreibbar ist. Dann wird die
        Datei direkt überschrieben.
        """
        path = self.settings.services_file
        content = json.dumps([c.model_dump() for c in self._clients.values()], indent=2)
        tmp: str | None = None
        try:
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
            with os.fdopen(fd, "w") as f:
                f.write(content)
            os.replace(tmp, path)
            return
        except OSError as e:
            logger.debug(f"Atomares Speichern von {path} nicht möglich ({e}), schreibe direkt.")
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)
        try:
            path.write_text(content)
        except OSError as e:
            logger.error(f"Fehler beim Speichern von {path}: {e}")

    # --- Abfragen ---

    def _is_running_locked(self, name: str) -> bool:
        thread = self._threads.get(name)
        return thread is not None and thread.is_alive()

    def list_clients(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {"serviceName": name, "running": self._is_running_locked(name)}
                for name in self._clients
            ]

    def log_path(self, name: str) -> Path:
        """Pfad der Logdatei. Nur für bekannte Clients, deren Namen das Model geprüft hat."""
        name = name.upper()
        with self._lock:
            if name not in self._clients:
                raise ClientNotFoundError(name)
        return self.settings.log_dir / f"{name}.log"

    # --- Änderungen ---

    def add(self, config: ClientConfig) -> str:
        name = config.serviceName.upper()
        with self._lock:
            if name in self._clients:
                raise ClientConflictError("Client already exists")
            self._clients[name] = config
            self.metrics_store.set_service_registered_status(name, 0)
            self._save_locked()
        return name

    def delete(self, name: str) -> str:
        name = name.upper()
        with self._lock:
            if name not in self._clients:
                raise ClientNotFoundError(name)
            if self._is_running_locked(name):
                raise ClientConflictError("Client is running. Stop it first.")
            self._clients.pop(name)
            self._threads.pop(name, None)
            self._stop_events.pop(name, None)
            self.metrics_store.remove_service(name)
            self._save_locked()
        self._close_client_logger(name)
        return name

    def start(self, name: str) -> str:
        name = name.upper()
        with self._lock:
            config = self._clients.get(name)
            if config is None:
                raise ClientNotFoundError(name)
            if self._is_running_locked(name):
                raise ClientConflictError("Client already running")

            stop_event = threading.Event()
            service_logger = self._client_logger(name)
            service_data = config.model_dump()
            servers = self.settings.eureka_server_urls

            def run() -> None:
                try:
                    service_logger.info("Starte Eureka-Client...")
                    self._lifecycle(service_data, self.metrics_store, stop_event, service_logger, servers)
                except Exception as e:
                    service_logger.exception("Fehler im eureka_lifecycle")
                    logger.error(f"Client {name} fehlgeschlagen: {e}")

            # Daemon-Thread: hängt ein Thread beim Shutdown, blockiert er den Prozess nicht
            thread = threading.Thread(target=run, daemon=True, name=f"eureka-{name}")
            self._stop_events[name] = stop_event
            self._threads[name] = thread
            thread.start()
        return name

    def stop(self, name: str, timeout: float | None = None) -> bool:
        """Stoppt einen Client. Gibt True zurück, wenn der Thread innerhalb des Timeouts beendet ist."""
        name = name.upper()
        with self._lock:
            if not self._is_running_locked(name):
                raise ClientConflictError("Client not running")
            thread = self._threads[name]
            self._stop_events[name].set()

        # Join außerhalb des Locks, damit andere Requests nicht warten müssen
        logger.info(f"Stoppe Client {name}...")
        thread.join(timeout=self.settings.stop_timeout if timeout is None else timeout)
        stopped = not thread.is_alive()
        if stopped:
            logger.info(f"Client {name} gestoppt.")
        else:
            logger.warning(f"Client {name} hat sich nicht rechtzeitig beendet, die Deregistrierung läuft noch.")
        return stopped

    def stop_all(self, timeout: float | None = None) -> None:
        """Setzt alle Stopp-Signale gleichzeitig und wartet insgesamt höchstens timeout Sekunden."""
        with self._lock:
            threads = {n: t for n, t in self._threads.items() if t.is_alive()}
            for name in threads:
                self._stop_events[name].set()
        if not threads:
            return

        logger.info(f"Stoppe {len(threads)} Clients...")
        deadline = time.monotonic() + (self.settings.stop_timeout if timeout is None else timeout)
        for name, thread in threads.items():
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                logger.warning(f"Client {name} hat sich nicht rechtzeitig beendet.")
        logger.info("Alle Clients gestoppt.")

    # --- Logging pro Client ---

    def _client_logger(self, name: str) -> logging.Logger:
        service_logger = logging.getLogger(f"eurekaclient.{name}")
        service_logger.setLevel(logging.INFO)
        service_logger.propagate = False
        log_path = (self.settings.log_dir / f"{name}.log").resolve()
        current = [h for h in service_logger.handlers
                   if isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == log_path]
        if not current:
            # Handler mit anderem Ziel (z. B. nach geändertem LOG_DIR) ersetzen
            self._close_client_logger(name)
            self.settings.log_dir.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                log_path,
                maxBytes=self.settings.log_max_bytes,
                backupCount=self.settings.log_backup_count,
            )
            handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
            service_logger.addHandler(handler)
        return service_logger

    @staticmethod
    def _close_client_logger(name: str) -> None:
        service_logger = logging.getLogger(f"eurekaclient.{name}")
        for handler in list(service_logger.handlers):
            service_logger.removeHandler(handler)
            handler.close()
