# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Robot-side client of the VLA MaaS. Depends only on ``vla-maas-protocol``.

The developer interface, for any arm, any cameras and any sensors:

- :class:`RobotDriver` (with :class:`RobotSpec`, :class:`RobotState`,
  :class:`Command`), :class:`Camera` and :class:`Sensor`: subclass one per
  vendor SDK, or wrap plain callables with :class:`FunctionDriver`,
  :class:`FunctionCamera`, :class:`FunctionSensor`.
- :func:`register_driver`, :func:`register_camera`, :func:`register_sensor`
  or the ``vla_maas_robot.*`` entry points: make a kind usable from robot
  files (see :mod:`vla_maas_robot.plugins`).
- :class:`Robot`: assemble an arm, its cameras and sensors in Python and run
  it against a gateway.
- :mod:`vla_maas_robot.testing`: conformance checks for your classes.
"""

from vla_maas_robot.cameras import Camera, FunctionCamera
from vla_maas_robot.driver import Command, FunctionDriver, RobotDriver, RobotSpec, RobotState, make_spec
from vla_maas_robot.plugins import available, register_camera, register_driver, register_sensor
from vla_maas_robot.robot import Robot
from vla_maas_robot.sensors import FunctionSensor, Sensor
from vla_maas_robot.task import TaskClient, TaskError
from vla_maas_robot.wetlab import WetLabClient, WetLabError, WetLabRun, WetLabTimeout

__version__ = "0.3.0"

__all__ = [
    "Camera",
    "Command",
    "FunctionCamera",
    "FunctionDriver",
    "FunctionSensor",
    "Robot",
    "RobotDriver",
    "RobotSpec",
    "RobotState",
    "Sensor",
    "TaskClient",
    "TaskError",
    "WetLabClient",
    "WetLabError",
    "WetLabRun",
    "WetLabTimeout",
    "available",
    "make_spec",
    "register_camera",
    "register_driver",
    "register_sensor",
]
