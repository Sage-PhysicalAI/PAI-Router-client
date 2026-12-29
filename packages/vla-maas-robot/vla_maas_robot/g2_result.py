"""Blocking G2 response assembly. No automatic motion retries."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SOURCES = ("joints", "base_pose", "curr_pose_hd", "end_effector", "motion_control_status")


@dataclass
class G2Result:
    run_id: str
    status: str
    plan: dict[str, Any]
    trajectory: dict[str, dict[str, dict[str, list[dict]]]]
    uploads: dict[str, str]
    session_id: str | None = None
    s3_path: str | None = None
    manifest_uri: str | None = None
    workflow_session_id: str | None = None
    workflow_s3_path: str | None = None
    workflow_manifest_uri: str | None = None
    workflow_status: str | None = None
    workflow_uploaded_blocks: int | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    pause_recommended: bool = False


def collect(events, on_event=None) -> G2Result:
    from .wetlab import WetLabError

    plan, tracks, nodes = {}, {}, {}
    confirmed, complete = set(), set()
    motion = None
    seen = set()

    def invalid(message):
        rid = plan.get("run_id")
        raise WetLabError(0, f"{message}. Check run {rid}, do not resubmit",
                          {"run_id": rid, "motion": motion})

    try:
        for ev in events:
            kind = ev["type"]
            if kind == "run.started":
                if plan:
                    invalid("Duplicate start")
                plan = dict(ev)
                branches = ev.get("action_chunks") or [
                    {"robot": ev["embodiment"], "indices": ev["action_chunk_indices"]}]
                for branch in branches:
                    for index in branch["indices"]:
                        key = (branch["robot"], index)
                        if key in seen:
                            invalid("Invalid block list")
                        seen.add(key)
                        tracks.setdefault(key[0], {})[str(index)] = {src: [] for src in SOURCES}
                if not seen:
                    invalid("Empty plan")
            if on_event is not None:
                on_event(ev)
            if kind in ("chunk.started", "chunk.motion_end", "chunk.data_end", "sample"):
                key = (ev["robot"], ev["block"])
                if key not in seen:
                    invalid("Unexpected robot or block")
                if kind == "chunk.started":
                    if key in nodes:
                        invalid("Duplicate block")
                    nodes[key] = ev["node_id"]
                if nodes.get(key) != ev["node_id"]:
                    invalid("Unexpected recording node")
                streams = tracks[key[0]][str(key[1])]
                if kind == "sample":
                    rows = streams[ev["source"]]
                    if key in complete or ev["seq"] != len(rows) or not isinstance(ev["data"], dict):
                        invalid("Missing or out-of-order sample")
                    rows.append(ev["data"])
                elif kind == "chunk.motion_end":
                    if ev["confirmed"] is True and ev["status"] == "succeeded":
                        confirmed.add(key)
                elif kind == "chunk.data_end":
                    if not ev["missing"] and all(rows and len(rows) == ev["counts"].get(src)
                                                for src, rows in streams.items()):
                        complete.add(key)
            elif kind == "motion.end":
                motion = ev
                if motion["status"] != "finished":
                    invalid(motion.get("error") or "Motion failed or cancelled")
            elif kind == "stream.end":
                if not plan or not motion or ev["status"] != "finished" or confirmed != seen:
                    invalid("Not all motions were confirmed")
                if ev["pending"] or complete != seen:
                    invalid(f"Incomplete trajectory for {sorted(seen - complete)}")
                return G2Result(plan["run_id"], "finished", plan, tracks, ev["uploads"],
                                ev.get("session_id"), ev.get("s3_path"), ev.get("manifest_uri"),
                                ev.get("workflow_session_id"), ev.get("workflow_s3_path"),
                                ev.get("workflow_manifest_uri"), ev.get("workflow_status"),
                                ev.get("workflow_uploaded_blocks"),
                                warnings=ev.get("warnings", []),
                                pause_recommended=ev.get("pause_recommended", False))
    except WetLabError as exc:
        if plan and not exc.body:
            invalid(str(exc))
        raise
    except (OSError, ValueError, KeyError, TypeError, EOFError) as exc:
        invalid(f"Response interrupted or invalid ({type(exc).__name__})")
    finally:
        close = getattr(events, "close", None)
        if close:
            close()
    invalid("Stream ended without stream.end")
