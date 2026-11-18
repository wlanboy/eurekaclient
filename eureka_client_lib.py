# eureka_client_lib.py
import logging
import os
import socket
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any

import requests

DEFAULT_EUREKA_SERVER_URL = "http://localhost:8761/eureka/apps/"

# (Connect, Read) in Sekunden. Ohne Timeout kann ein Request unbegrenzt hängen,
# dann reagiert der Client-Thread auch nicht mehr auf das Stopp-Signal.
REQUEST_TIMEOUT = (3.05, 10.0)

# Obergrenze für die Wartezeit zwischen zwei Registrierungs- oder Heartbeat-Runden
MAX_BACKOFF_SECS = 60


def normalize_server_url(url: str) -> str:
    """Bringt eine Eureka-URL auf die Form '<basis>/eureka/apps/'.

    Akzeptiert werden sowohl 'http://host:8761/eureka' als auch 'http://host:8761/eureka/apps/'.
    """
    url = url.strip().rstrip("/")
    if not url.endswith("/apps"):
        url += "/apps"
    return url + "/"


def parse_server_urls(value: str | None) -> list[str]:
    """Liest eine kommagetrennte Liste von Eureka-URLs."""
    if not value:
        return []
    return [normalize_server_url(u) for u in value.split(",") if u.strip()]


EUREKA_SERVER_URLS: list[str] = parse_server_urls(os.getenv("EUREKA_SERVER_URL")) or [DEFAULT_EUREKA_SERVER_URL]


class MetricsStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.successful_registrations_total: int = 0
        self.registration_errors_total: int = 0
        self.service_registered_status: dict[str, int] = {}

    def increment_successful_registrations(self) -> None:
        with self._lock:
            self.successful_registrations_total += 1

    def increment_registration_errors(self) -> None:
        with self._lock:
            self.registration_errors_total += 1

    def set_service_registered_status(self, service_name: str, status: int) -> None:
        with self._lock:
            self.service_registered_status[service_name] = status

    def remove_service(self, service_name: str) -> None:
        with self._lock:
            self.service_registered_status.pop(service_name, None)

    def get_metrics_data(self) -> dict[str, Any]:
        with self._lock:
            return {
                "successful_registrations_total": self.successful_registrations_total,
                "registration_errors_total": self.registration_errors_total,
                "service_registered_status": self.service_registered_status.copy()
            }

def get_ip_address(hostname: str) -> str:
    try:
        ip_addr = socket.gethostbyname(hostname)
        return ip_addr
    except socket.gaierror:
        print(f"Warnung: IP-Adresse für Hostname '{hostname}' konnte nicht ermittelt werden. Verwende '127.0.0.1'.")
        return "127.0.0.1"


def _instance_id(service_data: dict[str, Any]) -> str:
    return f"{service_data['hostName']}:{service_data['serviceName'].upper()}:{service_data['httpPort']}"


def eureka_request(
    method: str,
    path: str,
    servers: list[str] | None = None,
    logger: logging.Logger | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Schickt einen Request an den ersten erreichbaren Eureka-Server.

    Bei Verbindungsfehlern, Timeouts und 5xx-Antworten wird der nächste Server versucht.
    Antworten alle Server mit 5xx, kommt die letzte Antwort zurück. Ist keiner erreichbar,
    wird die letzte Exception geworfen.
    """
    servers = servers or EUREKA_SERVER_URLS
    send = getattr(requests, method.lower())
    last_response: requests.Response | None = None
    last_error: requests.exceptions.RequestException | None = None

    for base_url in servers:
        url = f"{base_url}{path}"
        try:
            response = send(url, timeout=REQUEST_TIMEOUT, **kwargs)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            if logger:
                logger.warning(f"Eureka-Server {base_url} nicht erreichbar: {e}")
            last_error = e
            continue
        if response.status_code >= 500 and len(servers) > 1:
            if logger:
                logger.warning(f"Eureka-Server {base_url} antwortet mit {response.status_code}, versuche nächsten.")
            last_response = response
            continue
        return response

    if last_response is not None:
        return last_response
    if last_error is not None:
        raise last_error
    raise requests.exceptions.ConnectionError("Keine Eureka-Server konfiguriert")


def register_instance(
    service_data: dict[str, Any],
    metrics_store: MetricsStore,
    logger: logging.Logger | None = None,
    servers: list[str] | None = None,
) -> bool:
    service_name = service_data["serviceName"].upper()
    host_name = service_data["hostName"]
    http_port = service_data["httpPort"]
    instance_id = _instance_id(service_data)

    ip_address = get_ip_address(host_name)
    secure_port = service_data.get("securePort", 443)
    data_center_info_name = service_data.get("dataCenterInfoName", "MyOwn")

    ssl_preferred = service_data.get("sslPreferred", False)

    if ssl_preferred:
        secure_port_enabled = "true"
        port_enabled = "false"
        scheme = "https"
        active_port = secure_port
    else:
        secure_port_enabled = "false"
        port_enabled = "true"
        scheme = "http"
        active_port = http_port

    instance_element = ET.Element("instance")
    ET.SubElement(instance_element, "instanceId").text = instance_id
    ET.SubElement(instance_element, "hostName").text = host_name
    ET.SubElement(instance_element, "app").text = service_name
    ET.SubElement(instance_element, "ipAddr").text = ip_address
    ET.SubElement(instance_element, "vipAddress").text = service_name.lower()
    ET.SubElement(instance_element, "secureVipAddress").text = service_name.lower()
    ET.SubElement(instance_element, "status").text = "UP"

    port_element = ET.SubElement(instance_element, "port", attrib={"enabled": port_enabled})
    port_element.text = str(http_port)

    secure_port_element = ET.SubElement(instance_element, "securePort", attrib={"enabled": secure_port_enabled})
    secure_port_element.text = str(secure_port)

    # URLs abhängig von SSL
    ET.SubElement(instance_element, "homePageUrl").text = f"{scheme}://{host_name}:{active_port}/"
    ET.SubElement(instance_element, "statusPageUrl").text = f"{scheme}://{host_name}:{active_port}{service_data['infoEndpointPath']}"
    ET.SubElement(instance_element, "healthCheckUrl").text = f"{scheme}://{host_name}:{active_port}{service_data['healthEndpointPath']}"

    data_center_info_element = ET.SubElement(instance_element, "dataCenterInfo",
                                             attrib={"class": "com.netflix.appinfo.InstanceInfo$DefaultDataCenterInfo"})
    ET.SubElement(data_center_info_element, "name").text = data_center_info_name

    xml_payload = ET.tostring(instance_element, encoding='utf-8', xml_declaration=True).decode('utf-8')

    if logger:
        logger.info(f"Versuche Registrierung von {service_name} mit IP: {ip_address}, active_port: {active_port}, DataCenter: {data_center_info_name}, SSL: {ssl_preferred}")
        logger.debug(f"XML-Payload:\n{xml_payload}")

    headers = {
        "Content-Type": "application/xml",
        "Accept": "application/xml"
    }

    try:
        response = eureka_request("POST", service_name, servers, logger, data=xml_payload, headers=headers)
        if response.status_code == 204:
            if logger:
                logger.info("Erfolgreich bei Eureka registriert.")
            metrics_store.increment_successful_registrations()
            metrics_store.set_service_registered_status(service_name, 1)
            return True
        if logger:
            logger.error(f"Fehler bei der Registrierung ({response.status_code}): {response.text}")
    except requests.exceptions.RequestException as e:
        if logger:
            logger.error(f"Verbindungsfehler bei Registrierung: {e}")
    except Exception:
        if logger:
            logger.exception("Unerwarteter Fehler bei Registrierung")

    metrics_store.increment_registration_errors()
    metrics_store.set_service_registered_status(service_name, 0)
    return False


def send_heartbeat(
    service_data: dict[str, Any],
    metrics_store: MetricsStore,
    logger: logging.Logger | None = None,
    max_retries: int = 3,
    servers: list[str] | None = None,
    stop_event: threading.Event | None = None,
) -> bool:
    """
    Sendet einen Heartbeat an Eureka mit Retry-Mechanismus.
    Bei 404 wird eine Neu-Registrierung durchgeführt.
    Ist stop_event gesetzt, bricht die Wartezeit zwischen den Versuchen sofort ab.
    """
    service_name = service_data["serviceName"].upper()
    path = f"{service_name}/{_instance_id(service_data)}"

    attempt = 0
    while attempt < max_retries:
        attempt += 1
        try:
            response = eureka_request("PUT", path, servers, logger)
            if response.status_code == 200:
                if logger:
                    logger.info(f"Heartbeat erfolgreich gesendet (Versuch {attempt}).")
                return True
            elif response.status_code == 404:
                if logger:
                    logger.warning("Heartbeat 404 – Instanz nicht gefunden. Starte Neu-Registrierung.")
                if register_instance(service_data, metrics_store, logger=logger, servers=servers):
                    if logger:
                        logger.info("Neu-Registrierung erfolgreich. Sende Heartbeat erneut.")
                    continue
                if logger:
                    logger.error("Neu-Registrierung fehlgeschlagen.")
                return False
            elif logger:
                logger.warning(f"Fehler beim Heartbeat ({response.status_code}): {response.text}")
        except requests.exceptions.RequestException as e:
            if logger:
                logger.error(f"Verbindungsfehler beim Heartbeat: {e}")
        except Exception:
            if logger:
                logger.exception("Unerwarteter Fehler beim Heartbeat")

        if attempt >= max_retries:
            break
        wait_time = min(2 * attempt, 10)
        if logger:
            logger.info(f"Warte {wait_time}s vor erneutem Heartbeat-Versuch...")
        if stop_event is not None:
            if stop_event.wait(wait_time):
                return False
        else:
            time.sleep(wait_time)

    if logger:
        logger.error("Alle Heartbeat-Versuche fehlgeschlagen.")
    metrics_store.set_service_registered_status(service_name, 0)
    return False


def deregister_instance(
    service_data: dict[str, Any],
    metrics_store: MetricsStore,
    logger: logging.Logger | None = None,
    servers: list[str] | None = None,
) -> None:
    service_name = service_data["serviceName"].upper()
    path = f"{service_name}/{_instance_id(service_data)}"

    if logger:
        logger.info(f"Versuche Deregistrierung von {path}")

    try:
        response = eureka_request("DELETE", path, servers, logger)
        if response.status_code == 200:
            if logger:
                logger.info("Erfolgreich von Eureka deregistriert.")
            metrics_store.set_service_registered_status(service_name, 0)
        elif logger:
            logger.warning(f"Fehler bei Deregistrierung ({response.status_code}): {response.text}")
    except requests.exceptions.RequestException as e:
        if logger:
            logger.error(f"Verbindungsfehler bei Deregistrierung: {e}")
    except Exception:
        if logger:
            logger.exception("Unerwarteter Fehler bei Deregistrierung")


def backoff_secs(attempt: int) -> int:
    """Wartezeit nach dem n-ten Fehlschlag: 5, 10, 20, 40, 60, 60, ... Sekunden."""
    return min(5 * 2 ** (attempt - 1), MAX_BACKOFF_SECS)


def eureka_lifecycle(
    service_data: dict[str, Any],
    metrics_store: MetricsStore,
    stop_event: threading.Event,
    logger: logging.Logger | None = None,
    servers: list[str] | None = None,
) -> None:
    """
    Verwaltet den Lebenszyklus eines Services bei Eureka.

    Der Lifecycle gibt nicht auf: Schlagen Registrierung oder Heartbeat fehl, wartet er mit
    wachsendem Backoff (bis MAX_BACKOFF_SECS) und registriert neu. Er endet nur über stop_event.
    Danach wird deregistriert, sofern die Registrierung mindestens einmal geklappt hat.
    """
    lease_renewal_interval = service_data.get("leaseInfo", {}).get("renewalIntervalInSecs", 30)

    if logger:
        logger.info("Starte Lebenszyklus.")

    registered = False
    ever_registered = False
    failures = 0

    while not stop_event.is_set():
        if registered:
            ok = send_heartbeat(service_data, metrics_store, logger=logger, max_retries=3,
                                servers=servers, stop_event=stop_event)
            if not ok and not stop_event.is_set():
                registered = False
                if logger:
                    logger.error("Heartbeat fehlgeschlagen. Registriere neu, sobald Eureka wieder erreichbar ist.")
        else:
            registered = register_instance(service_data, metrics_store, logger=logger, servers=servers)
            if registered:
                ever_registered = True
                if logger:
                    logger.info("Registrierung erfolgreich. Starte Heartbeat-Schleife.")

        if registered:
            failures = 0
            wait_time = lease_renewal_interval
        else:
            failures += 1
            wait_time = backoff_secs(failures)
            if logger:
                logger.warning(f"Eureka nicht verfügbar ({failures}. Fehlschlag), neuer Versuch in {wait_time}s...")

        if stop_event.wait(timeout=wait_time):
            break

    if logger:
        logger.info("Stopp-Signal empfangen.")

    if ever_registered:
        if logger:
            logger.info("Deregistriere Service von Eureka...")
        deregister_instance(service_data, metrics_store, logger=logger, servers=servers)
