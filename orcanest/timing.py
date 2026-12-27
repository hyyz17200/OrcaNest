"""Measured wall times for one request. Details stay in the local debug record."""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from .i18n import tr


@dataclass
class Timings:
    started: float = field(default_factory=time.perf_counter)
    seconds: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    milestones: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def measure(self, name):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, time.perf_counter() - start)

    def add(self, name, seconds):
        self.seconds[name] = self.seconds.get(name, 0.0) + max(0.0, seconds)

    def mark(self, name):
        self.milestones[name] = time.perf_counter() - self.started

    def record(self):
        return {"seconds": self.seconds.copy(), "counts": self.counts.copy(),
                "milestones": self.milestones.copy(), "wall": time.perf_counter() - self.started}

    def debug(self):
        data = self.record()
        logging.getLogger("orcanest.timing").debug("OrcaNest timing %s", data)
        return data

    def summary(self):
        # Stages are exclusive. Milestones and total wall time are never added to them.
        labels = [("prepare", tr("prepare", "准备")), ("support", tr("support", "支撑")),
                  ("solve", tr("solve", "求解")), ("validation", tr("check", "校验"))]
        fields = [f"{label} {self.seconds[key]:.1f}" for key, label in labels if key in self.seconds]
        if self.seconds.get("wait", 0) >= .1:
            fields.append(tr("wait", "等待") + f" {self.seconds['wait']:.1f}")
        return tr("Time · ", "耗时 · ") + " · ".join(fields) + tr(" s", " 秒") if fields else ""
