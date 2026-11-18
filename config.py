# config.py
"""Konfiguration des Webservers. Alle Werte kommen aus Environment-Variablen mit Defaults."""
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from eureka_client_lib import (
    DEFAULT_EUREKA_SERVER_URL,
    normalize_server_url,
    parse_server_urls,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    # Datei mit den verwalteten Clients, wird von der Web-UI beschrieben
    services_file: Path
    # Optionale Liste von Eureka-Servern ({"servers": [...]}), greift nur ohne EUREKA_SERVER_URL
    eureka_servers_file: Path
    # Verzeichnis für die Logdateien der einzelnen Clients
    log_dir: Path
    # Größe einer Logdatei, ab der rotiert wird
    log_max_bytes: int
    # Anzahl aufbewahrter rotierter Logdateien pro Client
    log_backup_count: int
    # Zeilen, die der Log-Stream beim Öffnen aus der bestehenden Datei liefert
    log_tail_lines: int
    # Wie lange Stop und Shutdown auf die Deregistrierung warten (Sekunden)
    stop_timeout: float
    # Eureka-Server in Failover-Reihenfolge, jeweils mit '/eureka/apps/' am Ende
    eureka_server_urls: list[str]


def load_eureka_server_urls(servers_file: Path) -> list[str]:
    """EUREKA_SERVER_URL (kommagetrennt) hat Vorrang, dann die JSON-Datei, dann localhost."""
    from_env = parse_server_urls(os.getenv("EUREKA_SERVER_URL"))
    if from_env:
        logger.info(f"{len(from_env)} Eureka-Server aus EUREKA_SERVER_URL.")
        return from_env

    if servers_file.exists():
        try:
            data = json.loads(servers_file.read_text())
            urls = [normalize_server_url(u) for u in data.get("servers", []) if isinstance(u, str) and u.strip()]
            if urls:
                logger.info(f"{len(urls)} Eureka-Server aus {servers_file} geladen.")
                return urls
            logger.warning(f"{servers_file} enthält keine Server.")
        except (OSError, ValueError, AttributeError) as e:
            logger.error(f"Fehler beim Laden von {servers_file}: {e}")

    logger.warning(f"Keine Eureka-Server konfiguriert, verwende {DEFAULT_EUREKA_SERVER_URL}")
    return [DEFAULT_EUREKA_SERVER_URL]


def load_settings() -> Settings:
    eureka_servers_file = Path(os.getenv("EUREKA_SERVERS_FILE", "eureka_server.json"))
    return Settings(
        services_file=Path(os.getenv("SERVICES_FILE", "services.json")),
        eureka_servers_file=eureka_servers_file,
        log_dir=Path(os.getenv("LOG_DIR", "logs")),
        log_max_bytes=int(os.getenv("LOG_MAX_BYTES", str(5 * 1024 * 1024))),
        log_backup_count=int(os.getenv("LOG_BACKUP_COUNT", "3")),
        log_tail_lines=int(os.getenv("LOG_TAIL_LINES", "200")),
        stop_timeout=float(os.getenv("STOP_TIMEOUT", "15")),
        eureka_server_urls=load_eureka_server_urls(eureka_servers_file),
    )
