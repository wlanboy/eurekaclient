import asyncio
import json
import threading
import time
from typing import Self

import pytest
import requests
import uvicorn

from logstream import follow_log

VALID_CLIENT = {
    "serviceName": "serviceone",
    "healthEndpointPath": "/actuator/health",
    "infoEndpointPath": "/actuator/info",
    "httpPort": 8080,
    "securePort": 8443,
    "hostName": "gmk.lan",
    "dataCenterInfoName": "MyOwn",
    "sslPreferred": True,
}


def fake_lifecycle(service_data, metrics_store, stop_event, logger, servers):
    logger.info(f"läuft gegen {servers}")
    stop_event.wait()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SERVICES_FILE", str(tmp_path / "services.json"))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("EUREKA_SERVER_URL", "http://a:8761/eureka,http://b:8761/eureka")
    monkeypatch.setenv("STOP_TIMEOUT", "2")
    return tmp_path


class LiveClient:
    """Startet die App mit uvicorn auf einem freien Port und spricht sie per requests an."""

    def __init__(self) -> None:
        from webserver import app

        self.app = app
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn ist nicht gestartet")
            time.sleep(0.01)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        return self

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        return requests.request(method, self.base_url + path, timeout=10, **kwargs)

    def get(self, path: str, **kwargs) -> requests.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> requests.Response:
        return self.request("POST", path, **kwargs)

    def delete(self, path: str, **kwargs) -> requests.Response:
        return self.request("DELETE", path, **kwargs)


@pytest.fixture
def client(env):
    with LiveClient() as c:
        c.app.state.registry._lifecycle = fake_lifecycle
        yield c


class TestHealth:
    def test_healthz(self, client):
        assert client.get("/healthz").json() == {"status": "ok"}

    def test_readyz(self, client):
        assert client.get("/readyz").status_code == 200


class TestClients:
    def test_add_and_list(self, client, env):
        assert client.post("/clients", json=VALID_CLIENT).status_code == 200
        assert client.get("/clients").json() == [{"serviceName": "SERVICEONE", "running": False}]

        saved = json.loads((env / "services.json").read_text())
        assert saved[0]["sslPreferred"] is True
        assert saved[0]["leaseInfo"] == {"renewalIntervalInSecs": 30, "durationInSecs": 90}

    def test_add_duplicate(self, client):
        client.post("/clients", json=VALID_CLIENT)
        assert client.post("/clients", json=VALID_CLIENT).status_code == 400

    @pytest.mark.parametrize("name", ["../etc", "<img src=x onerror=alert(1)>", "a b", "", "x" * 65])
    def test_rejects_invalid_service_name(self, client, name):
        assert client.post("/clients", json={**VALID_CLIENT, "serviceName": name}).status_code == 422

    def test_rejects_invalid_port(self, client):
        assert client.post("/clients", json={**VALID_CLIENT, "httpPort": 70000}).status_code == 422

    def test_delete(self, client):
        client.post("/clients", json=VALID_CLIENT)
        assert client.delete("/clients/serviceone").status_code == 200
        assert client.get("/clients").json() == []

    def test_delete_unknown(self, client):
        assert client.delete("/clients/nope").status_code == 404

    def test_start_stop(self, client):
        client.post("/clients", json=VALID_CLIENT)
        assert client.post("/clients/serviceone/start").status_code == 200
        assert client.get("/clients").json()[0]["running"] is True
        assert client.post("/clients/serviceone/start").status_code == 400
        assert client.delete("/clients/serviceone").status_code == 400

        response = client.post("/clients/serviceone/stop")
        assert response.status_code == 200
        assert client.get("/clients").json()[0]["running"] is False
        assert client.post("/clients/serviceone/stop").status_code == 400

    def test_lifecycle_gets_server_list(self, client, env):
        client.post("/clients", json=VALID_CLIENT)
        client.post("/clients/serviceone/start")
        client.post("/clients/serviceone/stop")
        log = (env / "logs" / "SERVICEONE.log").read_text()
        assert "http://a:8761/eureka/apps/" in log
        assert "http://b:8761/eureka/apps/" in log

    def test_stop_reports_running_deregistration(self, client):
        def stubborn(service_data, metrics_store, stop_event, logger, servers):
            stop_event.wait()
            release.wait(5)

        release = threading.Event()
        client.app.state.registry._lifecycle = stubborn
        client.post("/clients", json=VALID_CLIENT)
        client.post("/clients/serviceone/start")
        response = client.app.state.registry.stop("serviceone", timeout=0.1)
        assert response is False
        release.set()

    def test_start_unknown(self, client):
        assert client.post("/clients/nope/start").status_code == 404

    def test_concurrent_start_starts_one_thread(self, client):
        client.post("/clients", json=VALID_CLIENT)
        results = []

        def start():
            results.append(client.post("/clients/serviceone/start").status_code)

        threads = [threading.Thread(target=start) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == [200] + [400] * 9
        client.post("/clients/serviceone/stop")


class TestLoad:
    def test_skips_invalid_entries(self, env):
        (env / "services.json").write_text(json.dumps([VALID_CLIENT, {**VALID_CLIENT, "serviceName": "../x"}]))
        with LiveClient() as c:
            assert [x["serviceName"] for x in c.get("/clients").json()] == ["SERVICEONE"]


class TestLogs:
    def test_logs_unknown_client(self, client):
        assert client.get("/clients/nope/logs").status_code == 404

    def test_logs_path_traversal(self, client):
        assert client.get("/clients/..%2F..%2Fetc%2Fpasswd/logs").status_code == 404


def _disconnect_after(n):
    calls = {"n": 0}

    async def is_disconnected():
        calls["n"] += 1
        return calls["n"] > n

    return is_disconnected


def _append(path, text):
    with open(path, "a") as f:
        f.write(text)


async def _collect(gen):
    return [chunk async for chunk in gen]


class TestFollowLog:
    def test_tail_returns_last_lines(self, tmp_path):
        log = tmp_path / "x.log"
        log.write_text("".join(f"line {i}\n" for i in range(10)))
        chunks = asyncio.run(_collect(follow_log(log, 3, _disconnect_after(0), poll_interval=0)))
        assert chunks == ["line 7\nline 8\nline 9\n"]

    def test_follows_new_lines(self, tmp_path):
        log = tmp_path / "x.log"
        log.write_text("alt\n")

        async def run():
            gen = follow_log(log, 10, _disconnect_after(5), poll_interval=0)
            first = await anext(gen)
            _append(log, "neu\n")
            rest = [c async for c in gen]
            return first, rest

        first, rest = asyncio.run(run())
        assert first == "alt\n"
        assert rest == ["neu\n"]

    def test_follows_after_rotation(self, tmp_path):
        log = tmp_path / "x.log"
        log.write_text("alt alt alt\n")

        async def run():
            gen = follow_log(log, 10, _disconnect_after(5), poll_interval=0)
            await anext(gen)
            log.rename(tmp_path / "x.log.1")
            log.write_text("neu\n")
            return [c async for c in gen]

        assert asyncio.run(run()) == ["neu\n"]


class TestSave:
    def test_falls_back_to_direct_write(self, env, monkeypatch):
        """Bei einer einzeln gemounteten Datei schlägt os.replace mit EBUSY fehl."""
        from config import load_settings
        from eureka_client_lib import MetricsStore
        from models import ClientConfig
        from registry import ClientRegistry

        def busy(*args, **kwargs):
            raise OSError(16, "Device or resource busy")

        monkeypatch.setattr("registry.os.replace", busy)
        registry = ClientRegistry(load_settings(), MetricsStore())
        registry.add(ClientConfig.model_validate(VALID_CLIENT))

        saved = json.loads((env / "services.json").read_text())
        assert saved[0]["serviceName"] == "serviceone"
        assert not list(env.glob(".services.json.*.tmp"))
