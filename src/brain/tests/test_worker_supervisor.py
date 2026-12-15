import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import app
import news_service
import runner


def _get_json(port: int, path: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}{path}", timeout=2.0
        ) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read())
        finally:
            exc.close()


class WorkerSupervisorTests(unittest.TestCase):
    def _start_server(
        self, supervisor: app.WorkerSupervisor | None
    ) -> tuple[app.BrainHTTPServer, threading.Thread]:
        server = app.BrainHTTPServer(("127.0.0.1", 0), app.Handler)
        server.supervisor = supervisor
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    def test_healthz_ok_without_workers(self) -> None:
        server, thread = self._start_server(None)
        try:
            code, body = _get_json(server.server_port, "/healthz")
            self.assertEqual(code, 200)
            self.assertEqual(body["status"], "ok")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    def test_healthz_ok_when_workers_alive_and_stops_cleanly(self) -> None:
        def healthy_worker(stop_event: threading.Event, on_heartbeat) -> int:
            while not stop_event.is_set():
                on_heartbeat()
                stop_event.wait(0.05)
            return 0

        sup = app.WorkerSupervisor([("runner", healthy_worker)])
        sup.start()
        server, thread = self._start_server(sup)
        try:
            code, body = _get_json(server.server_port, "/healthz")
            self.assertEqual(code, 200)
            self.assertEqual(body["status"], "ok")
            self.assertTrue(body["workers"]["runner"]["alive"])
        finally:
            server.shutdown()
            server.server_close()
            sup.stop(timeout=2.0)
            thread.join(timeout=2.0)

    def test_healthz_fails_loud_503_on_worker_crash(self) -> None:
        def crashing_worker(stop_event: threading.Event, on_heartbeat) -> int:
            on_heartbeat()
            raise RuntimeError("boom")

        sup = app.WorkerSupervisor([("news", crashing_worker)])
        old_hook = threading.excepthook
        threading.excepthook = lambda _args: None
        try:
            sup.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                ok, _ = sup.health()
                if not ok:
                    break
                time.sleep(0.01)
        finally:
            threading.excepthook = old_hook

        server, thread = self._start_server(sup)
        try:
            code, body = _get_json(server.server_port, "/healthz")
            self.assertEqual(code, 503)
            self.assertEqual(body["status"], "degraded")
            self.assertFalse(body["workers"]["news"]["alive"])
            self.assertIn("error", body["workers"]["news"])
        finally:
            server.shutdown()
            server.server_close()
            sup.stop(timeout=2.0)
            thread.join(timeout=2.0)

    def test_healthz_fails_loud_503_on_unexpected_exit(self) -> None:
        def exiting_worker(stop_event: threading.Event, on_heartbeat) -> int:
            on_heartbeat()
            return 0

        sup = app.WorkerSupervisor([("runner", exiting_worker)])
        sup.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            ok, _ = sup.health()
            if not ok:
                break
            time.sleep(0.01)

        server, thread = self._start_server(sup)
        try:
            code, body = _get_json(server.server_port, "/healthz")
            self.assertEqual(code, 503)
            self.assertEqual(body["status"], "degraded")
            self.assertIn("exited unexpectedly", body["workers"]["runner"]["error"])
        finally:
            server.shutdown()
            server.server_close()
            sup.stop(timeout=2.0)
            thread.join(timeout=2.0)

    def test_runner_and_news_main_stop_on_event(self) -> None:
        stop_runner = threading.Event()
        with (
            mock.patch("runner.core_client.state", side_effect=OSError("offline")),
            mock.patch("runner.postmortem.review", return_value=0),
            mock.patch(
                "runner.rsi.evaluate_rsi_trigger", return_value={"pending": False}
            ),
        ):
            rc = runner.main(stop_event=stop_runner, on_heartbeat=stop_runner.set)
        self.assertEqual(rc, 0)

        stop_news = threading.Event()
        with (
            mock.patch("news_service.publish_macro_snapshots", return_value=None),
            mock.patch("news_service.events_now", return_value=[]),
            mock.patch("news_service.sync_news_halt", return_value=False),
        ):
            rc = news_service.main(stop_event=stop_news, on_heartbeat=stop_news.set)
        self.assertEqual(rc, 0)
