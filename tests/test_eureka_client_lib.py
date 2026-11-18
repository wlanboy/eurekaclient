import threading
from unittest.mock import MagicMock, patch

import pytest
import requests

from eureka_client_lib import (
    MAX_BACKOFF_SECS,
    REQUEST_TIMEOUT,
    MetricsStore,
    backoff_secs,
    deregister_instance,
    eureka_lifecycle,
    eureka_request,
    get_ip_address,
    normalize_server_url,
    parse_server_urls,
    register_instance,
    send_heartbeat,
)

SERVICE_DATA = {
    "serviceName": "testservice",
    "hostName": "localhost",
    "httpPort": 8080,
    "infoEndpointPath": "/actuator/info",
    "healthEndpointPath": "/actuator/health",
}


class TestMetricsStore:
    def test_initial_state(self):
        store = MetricsStore()
        data = store.get_metrics_data()
        assert data["successful_registrations_total"] == 0
        assert data["registration_errors_total"] == 0
        assert data["service_registered_status"] == {}

    def test_increment_successful_registrations(self):
        store = MetricsStore()
        store.increment_successful_registrations()
        store.increment_successful_registrations()
        assert store.get_metrics_data()["successful_registrations_total"] == 2

    def test_increment_registration_errors(self):
        store = MetricsStore()
        store.increment_registration_errors()
        assert store.get_metrics_data()["registration_errors_total"] == 1

    def test_set_service_registered_status(self):
        store = MetricsStore()
        store.set_service_registered_status("FOO", 1)
        assert store.get_metrics_data()["service_registered_status"]["FOO"] == 1

    def test_get_metrics_data_returns_copy(self):
        """Externe Änderungen am zurückgegebenen Dict dürfen den Store nicht verändern."""
        store = MetricsStore()
        store.set_service_registered_status("FOO", 1)
        data = store.get_metrics_data()
        data["service_registered_status"]["FOO"] = 99
        assert store.get_metrics_data()["service_registered_status"]["FOO"] == 1

    def test_thread_safety(self):
        store = MetricsStore()
        threads = [
            threading.Thread(target=store.increment_successful_registrations)
            for _ in range(100)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert store.get_metrics_data()["successful_registrations_total"] == 100


class TestGetIpAddress:
    def test_valid_hostname(self):
        assert get_ip_address("localhost") == "127.0.0.1"

    def test_invalid_hostname_falls_back(self):
        ip = get_ip_address("this.host.does.not.exist.invalid")
        assert ip == "127.0.0.1"


class TestRegisterInstance:
    def test_success_204(self):
        store = MetricsStore()
        mock_resp = MagicMock(status_code=204)
        with patch("eureka_client_lib.requests.post", return_value=mock_resp):
            result = register_instance(SERVICE_DATA, store)
        assert result is True
        data = store.get_metrics_data()
        assert data["successful_registrations_total"] == 1
        assert data["service_registered_status"]["TESTSERVICE"] == 1

    def test_failure_non_204(self):
        store = MetricsStore()
        mock_resp = MagicMock(status_code=500, text="Internal Error")
        with patch("eureka_client_lib.requests.post", return_value=mock_resp):
            result = register_instance(SERVICE_DATA, store)
        assert result is False
        data = store.get_metrics_data()
        assert data["registration_errors_total"] == 1
        assert data["service_registered_status"]["TESTSERVICE"] == 0

    def test_connection_error(self):
        store = MetricsStore()
        with patch("eureka_client_lib.requests.post", side_effect=requests.exceptions.ConnectionError):
            result = register_instance(SERVICE_DATA, store)
        assert result is False
        assert store.get_metrics_data()["registration_errors_total"] == 1

    def test_ssl_preferred_uses_https_urls(self):
        store = MetricsStore()
        ssl_data = {**SERVICE_DATA, "sslPreferred": True, "securePort": 8443}
        mock_resp = MagicMock(status_code=204)
        with patch("eureka_client_lib.requests.post", return_value=mock_resp) as mock_post:
            register_instance(ssl_data, store)
        xml_payload = mock_post.call_args[1]["data"]
        assert "https://" in xml_payload

    def test_no_ssl_uses_http_urls(self):
        store = MetricsStore()
        mock_resp = MagicMock(status_code=204)
        with patch("eureka_client_lib.requests.post", return_value=mock_resp) as mock_post:
            register_instance(SERVICE_DATA, store)
        xml_payload = mock_post.call_args[1]["data"]
        assert "http://" in xml_payload

    def test_instance_id_format(self):
        """instanceId muss das Format hostname:SERVICENAME:port haben."""
        store = MetricsStore()
        mock_resp = MagicMock(status_code=204)
        with patch("eureka_client_lib.requests.post", return_value=mock_resp) as mock_post:
            register_instance(SERVICE_DATA, store)
        xml_payload = mock_post.call_args[1]["data"]
        assert "localhost:TESTSERVICE:8080" in xml_payload


class TestSendHeartbeat:
    def test_success_200(self):
        store = MetricsStore()
        mock_resp = MagicMock(status_code=200)
        with patch("eureka_client_lib.requests.put", return_value=mock_resp):
            result = send_heartbeat(SERVICE_DATA, store)
        assert result is True

    def test_404_triggers_reregister_then_succeeds(self):
        store = MetricsStore()
        not_found = MagicMock(status_code=404)
        ok = MagicMock(status_code=200)
        reg_ok = MagicMock(status_code=204)
        with patch("eureka_client_lib.requests.put", side_effect=[not_found, ok]), \
             patch("eureka_client_lib.requests.post", return_value=reg_ok):
            result = send_heartbeat(SERVICE_DATA, store, max_retries=3)
        assert result is True

    def test_connection_error_exhausts_retries(self):
        store = MetricsStore()
        with patch("eureka_client_lib.requests.put", side_effect=requests.exceptions.ConnectionError), \
             patch("eureka_client_lib.time.sleep"):
            result = send_heartbeat(SERVICE_DATA, store, max_retries=2)
        assert result is False

    def test_non_200_non_404_exhausts_retries(self):
        store = MetricsStore()
        mock_resp = MagicMock(status_code=503, text="Service Unavailable")
        with patch("eureka_client_lib.requests.put", return_value=mock_resp), \
             patch("eureka_client_lib.time.sleep"):
            result = send_heartbeat(SERVICE_DATA, store, max_retries=2)
        assert result is False


class TestDeregisterInstance:
    def test_success_200_clears_status(self):
        store = MetricsStore()
        store.set_service_registered_status("TESTSERVICE", 1)
        mock_resp = MagicMock(status_code=200)
        with patch("eureka_client_lib.requests.delete", return_value=mock_resp):
            deregister_instance(SERVICE_DATA, store)
        assert store.get_metrics_data()["service_registered_status"]["TESTSERVICE"] == 0

    def test_connection_error_does_not_raise(self):
        store = MetricsStore()
        with patch("eureka_client_lib.requests.delete", side_effect=requests.exceptions.ConnectionError):
            deregister_instance(SERVICE_DATA, store)  # darf keine Exception werfen

    def test_non_200_does_not_raise(self):
        store = MetricsStore()
        mock_resp = MagicMock(status_code=404, text="Not Found")
        with patch("eureka_client_lib.requests.delete", return_value=mock_resp):
            deregister_instance(SERVICE_DATA, store)  # darf keine Exception werfen


class TestServerUrls:
    def test_normalize_adds_apps(self):
        assert normalize_server_url("http://gmk:8761/eureka") == "http://gmk:8761/eureka/apps/"

    def test_normalize_keeps_apps(self):
        assert normalize_server_url("http://gmk:8761/eureka/apps/") == "http://gmk:8761/eureka/apps/"

    def test_parse_comma_separated(self):
        assert parse_server_urls("http://a:8761/eureka, http://b:8761/eureka/apps") == [
            "http://a:8761/eureka/apps/",
            "http://b:8761/eureka/apps/",
        ]

    def test_parse_empty(self):
        assert parse_server_urls("") == []
        assert parse_server_urls(None) == []


SERVERS = ["http://a/eureka/apps/", "http://b/eureka/apps/"]


class TestEurekaRequest:
    def test_sets_timeout(self):
        with patch("eureka_client_lib.requests.put", return_value=MagicMock(status_code=200)) as mock_put:
            eureka_request("PUT", "X/1", SERVERS)
        assert mock_put.call_args.kwargs["timeout"] == REQUEST_TIMEOUT

    def test_failover_on_connection_error(self):
        ok = MagicMock(status_code=200)
        with patch("eureka_client_lib.requests.put",
                   side_effect=[requests.exceptions.ConnectionError, ok]) as mock_put:
            response = eureka_request("PUT", "X/1", SERVERS)
        assert response is ok
        assert mock_put.call_args_list[1].args[0] == "http://b/eureka/apps/X/1"

    def test_failover_on_timeout(self):
        ok = MagicMock(status_code=200)
        with patch("eureka_client_lib.requests.put", side_effect=[requests.exceptions.Timeout, ok]):
            assert eureka_request("PUT", "X/1", SERVERS) is ok

    def test_failover_on_5xx(self):
        ok = MagicMock(status_code=200)
        with patch("eureka_client_lib.requests.put", side_effect=[MagicMock(status_code=503), ok]):
            assert eureka_request("PUT", "X/1", SERVERS) is ok

    def test_all_unreachable_raises(self):
        with patch("eureka_client_lib.requests.put", side_effect=requests.exceptions.ConnectionError), \
             pytest.raises(requests.exceptions.ConnectionError):
            eureka_request("PUT", "X/1", SERVERS)

    def test_4xx_is_not_failed_over(self):
        not_found = MagicMock(status_code=404)
        with patch("eureka_client_lib.requests.put", return_value=not_found) as mock_put:
            assert eureka_request("PUT", "X/1", SERVERS) is not_found
        assert mock_put.call_count == 1


class TestEurekaLifecycle:
    def test_keeps_retrying_registration_until_stopped(self):
        """Früher war nach 10 Versuchen Schluss, jetzt läuft der Lifecycle bis zum Stopp-Signal."""
        stop_event = threading.Event()
        calls = []

        def failing_register(*args, **kwargs):
            calls.append(1)
            if len(calls) >= 15:
                stop_event.set()
            return False

        with patch("eureka_client_lib.register_instance", side_effect=failing_register), \
             patch("eureka_client_lib.backoff_secs", return_value=0), \
             patch("eureka_client_lib.deregister_instance") as mock_dereg:
            eureka_lifecycle(SERVICE_DATA, MetricsStore(), stop_event)
        assert len(calls) == 15
        mock_dereg.assert_not_called()

    def test_reregisters_after_heartbeat_failure(self):
        stop_event = threading.Event()
        heartbeats = iter([False, True])

        def heartbeat(*args, **kwargs):
            result = next(heartbeats)
            if result:
                stop_event.set()
            return result

        data = {**SERVICE_DATA, "leaseInfo": {"renewalIntervalInSecs": 0}}
        with patch("eureka_client_lib.register_instance", return_value=True) as mock_reg, \
             patch("eureka_client_lib.send_heartbeat", side_effect=heartbeat), \
             patch("eureka_client_lib.backoff_secs", return_value=0), \
             patch("eureka_client_lib.deregister_instance") as mock_dereg:
            eureka_lifecycle(data, MetricsStore(), stop_event)
        assert mock_reg.call_count == 2
        mock_dereg.assert_called_once()

    def test_backoff_is_capped(self):
        assert backoff_secs(1) == 5
        assert backoff_secs(2) == 10
        assert backoff_secs(20) == MAX_BACKOFF_SECS
