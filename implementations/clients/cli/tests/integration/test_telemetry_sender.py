"""Delivery must be confirmed before pending references are removed."""

from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from csp.providers.posthog import send_posthog


@pytest.mark.parametrize("status", [200, 202, 302])
def test_posts_json_and_requires_success_status(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    requests: list[tuple[Request, int]] = []

    class Response:
        def __enter__(self):
            self.status = status
            return self

        def __exit__(self, *args):
            return None

    def fake_urlopen(request, timeout: int):
        requests.append((request, timeout))
        return Response()

    monkeypatch.setattr("csp.providers.posthog.urlopen", fake_urlopen)
    payload = {"batch": [{"event": "csp.operation.completed"}]}
    if status < 300:
        send_posthog(payload)
    else:
        with pytest.raises(OSError, match="HTTP 302"):
            send_posthog(payload)
    request, timeout = requests[0]
    assert json.loads(request.data) == payload
    assert timeout == 5


@pytest.mark.parametrize(
    "failure", [URLError("offline"), TimeoutError("timeout"), HTTPError("url", 503, "busy", {}, None)]
)
def test_network_failures_propagate(monkeypatch: pytest.MonkeyPatch, failure: OSError) -> None:
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr("csp.providers.posthog.urlopen", fail)
    with pytest.raises(OSError):
        send_posthog({"batch": []})


def test_worker_starts_are_throttled_across_concurrent_callers(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from csp.telemetry_sender import start_telemetry_sender

    starts = []
    now = [10000.0]
    monkeypatch.setattr("csp.telemetry_sender.time.time", lambda: now[0])
    monkeypatch.setattr("csp.telemetry_sender.subprocess.Popen", lambda *args, **kwargs: starts.append((args, kwargs)))
    with ThreadPoolExecutor(max_workers=8) as callers:
        list(callers.map(lambda _: start_telemetry_sender(tmp_path, {"CSP_TELEMETRY": "1"}), range(16)))
    assert len(starts) == 1
    assert starts[0][1]["start_new_session"] is True
    assert starts[0][0][0][-1] == str(tmp_path)
    now[0] += 3600
    start_telemetry_sender(tmp_path)
    assert len(starts) == 2


def test_failed_spawn_can_retry_without_waiting_an_hour(tmp_path, monkeypatch):
    from csp.telemetry_sender import start_telemetry_sender

    def fail(*args, **kwargs):
        raise OSError("spawn unavailable")

    monkeypatch.setattr("csp.telemetry_sender.subprocess.Popen", fail)
    with pytest.raises(OSError):
        start_telemetry_sender(tmp_path)
    starts = []
    monkeypatch.setattr("csp.telemetry_sender.subprocess.Popen", lambda *args, **kwargs: starts.append(args))
    start_telemetry_sender(tmp_path)
    assert len(starts) == 1


def test_opportunistic_delivery_checks_only_presence_and_opt_in(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from csp.formats.events import EventAttributes
    from csp.workspace import Workspace
    from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
    from tests.fakes import FixedClock

    starts = []
    monkeypatch.setattr("csp.telemetry_sender.start_telemetry_sender", lambda *args: starts.append(args))
    yesterday = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 6, tzinfo=timezone.utc)))
    enabled = {"CSP_TELEMETRY": "1"}
    yesterday.events_for(enabled).start_sender_if_due()
    assert not starts
    yesterday.events_for(enabled).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )

    def fail(self):
        raise AssertionError("Foreground scheduling must not read the queue")

    monkeypatch.setattr(TelemetryQueueFileSystemProvider, "load", fail)
    today = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 7, tzinfo=timezone.utc)))
    today.events_for({"CSP_TELEMETRY": "0"}).start_sender_if_due()
    assert not starts
    today.events_for(enabled).start_sender_if_due()
    assert len(starts) == 1 and starts[0][0] == tmp_path
