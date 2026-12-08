# SPDX-License-Identifier: MIT
"""Episode recording interface for the task orchestrator data loop (P0; upload is P3).

The recorder writes newline-delimited JSON locally, one line per event, so a
robot can keep recording while offline and a later uploader can resume from the
file. Metadata and statistics are recorded by default; raw frames and action
chunks are opt-in (``include_frames``) because they are large and may be
sensitive. The P3 path adds object storage, dataset versions and training
hand-off; this module is the stable seam those build on.

Events written by ``robotctl task``:

* ``plan``: the task id, instruction, plan and per-subtask assignments;
* ``boundary``: a subtask boundary (state, sensors, optional snapshot summary);
* ``result``: success/failure, seconds and the episode metrics.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any


def _jsonable(value: Any) -> Any:
    """JSON-safe numbers/lists; numpy is optional here so duck-type its arrays."""
    if hasattr(value, "tolist"):
        return value.tolist()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class EpisodeRecorder:
    """Append-only JSONL recorder; safe to call from the control thread."""

    def __init__(self, path: str | Path, include_frames: bool = False, flush: bool = True) -> None:
        self.path = Path(path)
        self.include_frames = include_frames
        self.flush = flush
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("a", encoding="utf-8")

    def record(self, kind: str, **fields: Any) -> dict:
        event = {"at": time.time(), "kind": kind, **{k: _jsonable(v) for k, v in fields.items()}}
        line = json.dumps(event, ensure_ascii=False, default=str)
        with self._lock:
            self._file.write(line + "\n")
            if self.flush:
                self._file.flush()
        return event

    def plan(self, *, task_id: str, instruction: str, plan: dict, assignments: list[dict]) -> dict:
        return self.record(
            "plan",
            task_id=task_id,
            instruction=instruction,
            plan=plan,
            assignments=assignments,
        )

    def boundary(
        self,
        *,
        task_id: str,
        subtask_id: str,
        route: str,
        plan_revision: int,
        state: dict | None = None,
        snapshot: dict | None = None,
        sensors: dict | None = None,
    ) -> dict:
        frames = None
        if snapshot is not None:
            if self.include_frames:
                frames = snapshot.get("images") or {}
            else:
                frames = {role: len(data) for role, data in (snapshot.get("images") or {}).items()}
        return self.record(
            "boundary",
            task_id=task_id,
            subtask_id=subtask_id,
            route=route,
            plan_revision=plan_revision,
            state=state,
            sensors=sensors,
            frames=frames,
        )

    def result(
        self,
        *,
        task_id: str,
        subtask_id: str,
        success: bool,
        seconds: float | None = None,
        error: str | None = None,
        metrics: dict | None = None,
    ) -> dict:
        return self.record(
            "result",
            task_id=task_id,
            subtask_id=subtask_id,
            success=bool(success),
            seconds=seconds,
            error=error,
            metrics=metrics or {},
        )

    def close(self) -> None:
        with self._lock:
            if not self._file.closed:
                self._file.close()

    def __enter__(self) -> EpisodeRecorder:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class NullRecorder:
    """The default when ``--record`` is not given; keeps call sites branch-free."""

    def record(self, kind: str, **fields: Any) -> dict:
        return {"kind": kind, **fields}

    def plan(self, **_: Any) -> dict:
        return {}

    def boundary(self, **_: Any) -> dict:
        return {}

    def result(self, **_: Any) -> dict:
        return {}

    def close(self) -> None:
        return None
