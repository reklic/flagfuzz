"""Dashboard: a small web server with a run button and a live heat matrix."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

from flask import Flask, jsonify, send_from_directory

from .client import FlagsmithError
from .demo import ensure_demo
from .engine import Config, Fuzzer, Workspace, prepare, run_count

STATIC = os.path.join(os.path.dirname(__file__), "static")


class App:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.fuzzer = Fuzzer(config)
        self.lock = threading.Lock()
        self.connection: dict[str, Any] = {"state": "connecting", "error": None}
        self.workspace: Workspace | None = None
        self.thread: threading.Thread | None = None

    def connect_forever(self) -> None:
        """Keep trying until Flagsmith is up and the project is resolved."""
        while True:
            try:
                client = self.config.client()
                client.wait_until_healthy()
                if self.config.demo:
                    ensure_demo(self.config, client)
                workspace = prepare(self.config, client)
                with self.lock:
                    self.workspace = workspace
                    self.connection = {"state": "ready", "error": None}
                return
            except Exception as exc:
                with self.lock:
                    self.connection = {"state": "connecting", "error": str(exc)}
                time.sleep(5)

    def status(self) -> dict[str, Any]:
        with self.lock:
            connection = dict(self.connection)
            workspace = self.workspace
        data: dict[str, Any] = {
            "connection": connection,
            "flagsmith_url": self.config.public_url,
            "test_cmd": self.config.test_cmd,
            "run": self.fuzzer.snapshot(),
        }
        if workspace:
            data.update(
                project=workspace.project["name"],
                project_id=workspace.project["id"],
                baseline_env=workspace.baseline_env["name"],
                fuzz_env=workspace.fuzz_env["name"],
                fuzz_env_key=workspace.fuzz_key,
                flags=[{k: f[k] for k in ("name", "baseline", "description")} for f in workspace.flags],
                planned_runs=run_count(len(workspace.flags)),
            )
        return data

    def start_run(self) -> tuple[dict[str, Any], int]:
        with self.lock:
            if self.connection["state"] != "ready":
                return {"error": "Not connected to Flagsmith yet."}, 409
            if self.thread and self.thread.is_alive():
                return {"error": "A run is already in progress."}, 409

            def work() -> None:
                try:
                    # Re-read flags and the baseline so each run reflects Flagsmith right now.
                    workspace = prepare(self.config, self.workspace.client if self.workspace else None)
                    with self.lock:
                        self.workspace = workspace
                    self.fuzzer.run(workspace)
                except FlagsmithError as exc:
                    self.fuzzer._update(status="error", error=str(exc))

            self.fuzzer._update(status="running", error=None, current="starting")
            self.thread = threading.Thread(target=work, daemon=True)
            self.thread.start()
        return {"ok": True}, 202


def create_app(config: Config | None = None) -> Flask:
    config = config or Config.from_env()
    state = App(config)
    threading.Thread(target=state.connect_forever, daemon=True).start()

    app = Flask(__name__, static_folder=None)

    @app.get("/")
    def index():  # type: ignore[no-untyped-def]
        return send_from_directory(STATIC, "index.html")

    @app.get("/api/status")
    def status():  # type: ignore[no-untyped-def]
        return jsonify(state.status())

    @app.post("/api/run")
    def run():  # type: ignore[no-untyped-def]
        body, code = state.start_run()
        return jsonify(body), code

    return app


def main() -> None:
    port = int(os.environ.get("FLAGFUZZ_PORT", "8088"))
    create_app().run(host="0.0.0.0", port=port, threaded=True)


if __name__ == "__main__":
    main()
