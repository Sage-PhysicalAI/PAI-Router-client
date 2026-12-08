"""Prepare or send one recorded observation. This script never drives a robot.

Example contract only: Piper, six joints, front/wrist RGB at 224x224,
one gripper channel, absolute joint_pos + gripper actions.
The service must confirm a route with this contract before --send is used.
"""

from __future__ import annotations

import argparse
import os
import time
import uuid

import numpy as np


def prepare(path: str, instruction: str) -> dict:
    with np.load(path, allow_pickle=False) as data:
        images = {}
        for role in ("front", "wrist"):
            value = data[role]
            if value.shape != (224, 224, 3) or value.dtype != np.uint8:
                raise ValueError(f"{role}: expected uint8[224,224,3], got {value.dtype}{value.shape}")
            images[role] = np.ascontiguousarray(value)
        state = {}
        for name, width in (("joint_pos", 6), ("gripper", 1)):
            value = np.asarray(data[name], dtype=np.float32)
            if value.shape != (width,) or not np.isfinite(value).all():
                raise ValueError(f"{name}: expected {width} finite values")
            state[name] = value.copy()
        if not 0.0 <= state["gripper"][0] <= 1.0:
            raise ValueError("gripper must be in [0, 1]")
    return {
        "type": "obs",
        "seq": 0,
        "t": time.monotonic(),
        "episode_id": str(uuid.uuid4()),
        "instruction": instruction,
        "images": images,
        "state": state,
    }


def send(obs: dict) -> None:
    from vla_maas_protocol import RobotHello
    from vla_maas_robot.client import PolicyClient
    from vla_maas_robot.credentials import resolve_key

    required = ("MAAS_GATEWAY", "MAAS_MODEL", "MAAS_ROBOT_ID")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("Set the supplied service values: " + ", ".join(missing))
    gateway = os.environ["MAAS_GATEWAY"]
    api_key = resolve_key(gateway)
    if not api_key:
        raise ValueError('Run robotctl login --gateway "$MAAS_GATEWAY" or set VLA_MAAS_API_KEY')
    client = PolicyClient(
        gateway=gateway,
        model=os.environ["MAAS_MODEL"],
        robot_id=os.environ["MAAS_ROBOT_ID"],
        api_key=api_key,
        embodiment="piper",
    )
    hello = RobotHello(
        robot_id=os.environ["MAAS_ROBOT_ID"],
        embodiment="piper",
        dof=6,
        images=["front", "wrist"],
        state=["joint_pos", "gripper"],
        action_spaces=["joint_pos"],
        image_encodings=["raw"],
    )
    try:
        server = client.connect(hello)
        if server.requires.images != {"front": [224, 224], "wrist": [224, 224]}:
            raise ValueError("This example needs exactly front/wrist 224x224 images")
        if set(server.requires.state) != {"joint_pos", "gripper"}:
            raise ValueError("This example needs exactly joint_pos and gripper state")
        if server.requires.sensors:
            raise ValueError("This recorded example does not provide additional sensors")
        if server.provides.space != "joint_pos" or set(server.provides.fields) != {"joint_pos", "gripper"}:
            raise ValueError("This example expects joint_pos and gripper targets only")
        # A recorded frame's timestamp is a new local replay reference, not
        # the original robot capture time. Never execute these targets.
        obs["t"] = time.monotonic()
        reply = client.request(obs)
        if reply.get("type") == "stop":
            print("Stop received:", reply.get("reason"))
            return
        if reply.get("type") != "actions":
            raise ValueError(f"Unexpected response type: {reply.get('type')!r}")
        if reply.get("seq") != obs["seq"] or reply.get("t_obs") != obs["t"]:
            raise ValueError("Response does not match this observation")
        if reply.get("mode") != "absolute" or reply.get("space") != "joint_pos":
            raise ValueError("Unexpected action semantics")
        hz = float(reply["control_hz"])
        if not np.isfinite(hz) or hz <= 0:
            raise ValueError("Invalid control_hz")
        rows = None
        for field, width in (("joint_pos", 6), ("gripper", 1)):
            targets = np.asarray(reply["actions"][field])
            if targets.ndim != 2 or targets.shape[1] != width or not np.isfinite(targets).all():
                raise ValueError(f"Invalid {field} targets")
            if len(targets) == 0:
                raise ValueError("Empty action chunk")
            if field == "gripper" and not ((targets >= 0.0) & (targets <= 1.0)).all():
                raise ValueError("Gripper targets must be in [0, 1]")
            if rows is not None and len(targets) != rows:
                raise ValueError("Action fields have different horizons")
            rows = len(targets)
            print(field, "shape:", targets.shape, "first target:", targets[0] if rows else "empty")
        print("session_id:", client.session_id)
        print("control_hz:", hz, "round_trip_ms:", client.last_rtt_ms, "server_ms:", client.last_server_ms)
        print("Inspection complete. No robot commands were sent.")
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observation", required=True, help="Recorded NPZ with front, wrist, joint_pos, gripper")
    parser.add_argument("--instruction", required=True)
    parser.add_argument("--send", action="store_true", help="Send one real inference request; never execute actions")
    args = parser.parse_args()
    obs = prepare(args.observation, args.instruction)
    print("Prepared observation:", {k: (v.shape, str(v.dtype)) for k, v in {**obs["images"], **obs["state"]}.items()})
    if args.send:
        send(obs)
    else:
        print("Local preparation only. No connection or model inference occurred. Use --send for a real request.")


if __name__ == "__main__":
    main()
