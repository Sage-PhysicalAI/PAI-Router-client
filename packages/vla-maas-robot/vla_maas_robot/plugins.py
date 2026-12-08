# SPDX-License-Identifier: MIT
"""Where driver, camera and sensor kinds come from.

A ``kind`` in a robot file (``driver.kind``, ``cameras.<role>.kind``,
``sensors.<name>.kind``) resolves, in this order, to:

1. a kind registered at run time with :func:`register_driver`,
   :func:`register_camera` or :func:`register_sensor`;
2. a built-in kind (``mock``, ``piper``, ``arx``, ``quanta_x1_pro``,
   ``quanta_x1_pro_mock`` and ``roboapi`` drivers; ``mock``, ``uvc``,
   ``realsense``, ``quanta`` and ``roboapi`` cameras; ``mock`` sensor; the
   ``roboapi`` kinds load RoboAPI adapter packages by their entry points);
3. a kind another installed package declares as an entry point in the group
   ``vla_maas_robot.drivers`` / ``vla_maas_robot.cameras`` /
   ``vla_maas_robot.sensors``::

       [project.entry-points."vla_maas_robot.drivers"]
       myarm = "maas_myarm.driver:MyArmDriver"

4. an import path written straight into the file, ``"package.module:Class"``.

So a new arm, camera or sensor never needs a change to this package: write
the class in your own package and point a kind at it.
"""

from __future__ import annotations

import importlib
from importlib.metadata import entry_points
from typing import Any

GROUPS = ("drivers", "cameras", "sensors")

# group -> kind -> "module:Class" (built in; imported lazily so vendor SDKs stay optional)
BUILTIN: dict[str, dict[str, str]] = {
    "drivers": {
        "mock": "vla_maas_robot.drivers.mock:MockDriver",
        "piper": "vla_maas_robot.drivers.piper:PiperDriver",
        "arx": "vla_maas_robot.drivers.arx:ArxDriver",
        "quanta_x1_pro": "vla_maas_robot.drivers.quanta.driver:QuantaX1ProDriver",
        "quanta_x1_pro_eef": "vla_maas_robot.drivers.quanta.pose_driver:QuantaX1ProPoseDriver",
        "quanta_x1_pro_mock": "vla_maas_robot.drivers.quanta.mock:QuantaX1ProMockDriver",
        "roboapi": "vla_maas_robot.drivers.roboapi:RoboApiDriver",
    },
    "cameras": {
        "mock": "vla_maas_robot.cameras:MockCamera",
        "uvc": "vla_maas_robot.cameras:UVCCamera",
        "realsense": "vla_maas_robot.cameras:RealSenseCamera",
        "quanta": "vla_maas_robot.drivers.quanta.camera:QuantaCamera",
        "roboapi": "vla_maas_robot.drivers.roboapi:RoboApiCamera",
    },
    "sensors": {
        "mock": "vla_maas_robot.sensors:MockSensor",
    },
}

_REGISTERED: dict[str, dict[str, Any]] = {g: {} for g in GROUPS}


class PluginError(ValueError):
    pass


def _group(group: str) -> str:
    if group not in GROUPS:
        raise ValueError(f"group must be one of {GROUPS}, got {group!r}")
    return group


def register(group: str, kind: str, target: Any) -> None:
    """Register ``kind`` in ``group``; ``target`` is a class, a factory or ``"module:Class"``."""
    if not kind or ":" in kind:
        raise PluginError(f"kind must be a plain name, got {kind!r}")
    _REGISTERED[_group(group)][kind] = target


def register_driver(kind: str, target: Any) -> None:
    register("drivers", kind, target)


def register_camera(kind: str, target: Any) -> None:
    register("cameras", kind, target)


def register_sensor(kind: str, target: Any) -> None:
    register("sensors", kind, target)


def _entry_points(group: str) -> dict[str, Any]:
    return {ep.name: ep for ep in entry_points(group=f"vla_maas_robot.{group}")}


def _load_path(path: str) -> Any:
    module, _, name = path.partition(":")
    if not module or not name:
        raise PluginError(f"expected 'package.module:Class', got {path!r}")
    obj: Any = importlib.import_module(module)
    for part in name.split("."):
        obj = getattr(obj, part)
    return obj


def available(group: str) -> dict[str, str]:
    """``kind -> where it comes from`` (``registered``, ``builtin`` or the providing distribution)."""
    out = {k: "builtin" for k in BUILTIN[_group(group)]}
    for name, ep in _entry_points(group).items():
        dist = getattr(ep, "dist", None)
        out.setdefault(name, f"entry point ({dist.name if dist else ep.value})")
    for name in _REGISTERED[group]:
        out[name] = "registered"
    return dict(sorted(out.items()))


def resolve(group: str, kind: str | None) -> Any:
    """The class (or factory) for ``kind`` in ``group``."""
    _group(group)
    if not kind:
        raise PluginError(f"{group[:-1]} needs a kind; available: {sorted(available(group))}")
    if kind in _REGISTERED[group]:
        target = _REGISTERED[group][kind]
        return _load_path(target) if isinstance(target, str) else target
    if kind in BUILTIN[group]:
        return _load_path(BUILTIN[group][kind])
    eps = _entry_points(group)
    if kind in eps:
        return eps[kind].load()
    if ":" in kind:
        try:
            return _load_path(kind)
        except (ImportError, AttributeError) as exc:
            raise PluginError(f"cannot load {group[:-1]} {kind!r}: {exc}") from exc
    raise PluginError(f"unknown {group[:-1]} kind {kind!r}; available: {sorted(available(group))}")


def build(group: str, cfg: dict) -> Any:
    """Instantiate ``cfg["kind"]`` with the remaining keys as keyword arguments."""
    cfg = dict(cfg)
    kind = cfg.pop("kind", None)
    return resolve(group, kind)(**cfg)
