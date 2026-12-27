"""Batch already-validated running updates; lifecycle messages are immediate."""

from __future__ import annotations

import threading
import time
from contextvars import copy_context


class Updates:
    """One timer per run, with no candidate filtering and no lost log lines."""

    def __init__(self, post, interval=1.0):
        self.post, self.interval = post, interval
        self.lock = threading.RLock()
        self.pending = {}
        self.lines = []
        self.timer = None
        self.closed = False
        self.last = time.monotonic()

    def queue(self, message):
        with self.lock:
            if self.closed:
                return
            if message["type"] == "log":
                self.lines.append(message["line"])
            else:
                self.pending[message["type"]] = message
            if self.timer is None:
                self.timer = threading.Timer(max(0, self.interval - (time.monotonic() - self.last)),
                                             copy_context().run, args=(self.flush,))
                self.timer.daemon = True
                self.timer.start()

    def flush(self, final=False):
        with self.lock:
            if self.closed:
                return
            if self.timer:
                self.timer.cancel()
            self.timer = None
            pending, self.pending = self.pending, {}
            lines, self.lines = self.lines, []
            self.last = time.monotonic()
            if final:
                self.closed = True
            for message in pending.values():
                self.post(message)
            if lines:
                self.post({"type": "log", "line": "\n".join(lines)})

    def close(self):
        self.flush(final=True)
