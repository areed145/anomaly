"""``sigint serve``: Sigint headless, as a service.

One process that, depending on its options:

* serves the REST API (``/docs``, ``/health``, the monitor endpoints), always;
* runs the scheduler against a historian (``--source``), pulling every active asset each ``--every`` and forwarding
  events to the alert sinks (``--sink`` / ``SIGINT_SINKS``);
* serves the read-only diagnostics UI at ``/ui`` (``--ui``).

Interactive use goes through the keyboard console (``sigint`` with no command); this is the other way to run Sigint.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any


def state_url(url: str | None = None) -> str:
    return url or os.environ.get("SIGINT_STATE_URL", "sqlite:///sigint_state.db")


@dataclass
class Headless:
    """The pieces ``sigint serve`` runs: the ASGI app, and the scheduler when there is a source."""

    app: Any
    url: str
    runner: Any = None
    every: str = "15min"
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    runs: int = 0
    last: dict | None = None
    error: str | None = None

    def start(self, max_runs: int | None = None, on_run: Any = None) -> None:
        """Start the scheduler in a background thread (no-op without a source)."""
        if self.runner is None:
            return

        def report(rep):
            self.runs += 1
            self.last = rep.summary()
            if on_run is not None:
                on_run(rep)

        def body():
            try:
                self.runner.loop(every=self.every, max_runs=max_runs, stop=self.stop, on_run=report)
            except Exception as e:  # keep serving the API; /health and the UI show the error
                self.error = f"{type(e).__name__}: {e}"

        self.thread = threading.Thread(target=body, name="sigint-scheduler", daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=10)

    def status(self) -> dict[str, Any]:
        running = self.thread is not None and self.thread.is_alive() and not self.stop.is_set()
        return {"scheduler": "running" if running else ("failed" if self.error else "off"),
                "source": getattr(getattr(self.runner, "source", None), "name", None), "every": self.every,
                "runs": self.runs, "last": self.last, "error": self.error}


def build(url: str | None = None, source: str | None = None, every: str = "15min", ui: bool = False,
          sinks: list[str] | None = None, **runner_kw) -> Headless:
    """Build the app (API, optional UI) and the scheduler for ``source``; nothing runs until :meth:`Headless.start`."""
    url = state_url(url)
    os.environ["SIGINT_STATE_URL"] = url  # the API's MonitorService reads it
    from .service.app import create_app

    app = create_app()
    h = Headless(app=app, url=url, every=every)
    if source:
        from .alerts import load_sinks
        from .runner import Runner

        snk = [s for _, s in load_sinks(sinks)] or None
        h.runner = Runner.from_url(url, source, sinks=snk, every=every, **runner_kw)
    app.state.headless = h

    @app.get("/health/scheduler", include_in_schema=False)
    def scheduler_status():
        return h.status()

    if ui:
        from .service.ui import mount_ui

        mount_ui(app, url, status=h.status)
    return h


def serve(host: str = "0.0.0.0", port: int = 8000, **kw) -> int:
    import uvicorn

    from .console import console

    h = build(**kw)
    parts = [f"API on http://{host}:{port}/docs"]
    if kw.get("ui"):
        parts.append(f"diagnostics UI on http://{host}:{port}/ui")
    if h.runner is not None:
        parts.append(f"scheduling every {h.every} from {h.runner.source.name}")
    console.print("[sig.title]sigint serve[/]  " + "  ·  ".join(parts))
    h.start()
    try:
        uvicorn.run(h.app, host=host, port=port)
    finally:
        h.close()
    return 0
