# SPDX-License-Identifier: MIT
"""X Square Robot (自变量) Quanta X1 Pro (量子一号 Pro): wheeled dual arm, base and lift held still.

Ported from the robot's Dream Labs integration (``dream-quanta-x1-pro``),
which runs on the robot's own host next to the vendor stack:

- the manufacturer gRPC SDK on ``127.0.0.1:50051`` (container
  ``ex001-sdk_server-1``): joint and gripper targets, work / control modes,
  the client heartbeat, and the head and wrist camera streams;
- the vendor ROS 2 stack (container ``ex001-robot_client-1``): joint feedback
  (the SDK's generic topic subscription crashes under continuous feedback, so
  a ROS subscriber inside the container streams JSON lines to this process)
  and the manufacturer's paired-arm homing, controller mode 9.

Modules: :mod:`.sdk` (gRPC transport, heartbeat session, exit keeper),
:mod:`.feedback` (ROS feedback worker), :mod:`.driver` (the
``quanta_x1_pro`` driver), :mod:`.mock` (the ``quanta_x1_pro_mock`` driver:
the same code over a simulated robot, for gateway tests without the hardware),
:mod:`.camera` (the ``quanta`` camera kind).
``ros_feedback.py`` and ``ros_home.py`` are not imported here: they run
inside the container under its own Python and ROS environment.

Needs ``vla-maas-robot[quanta]`` (grpcio, grpcio-reflection, protobuf,
Pillow) and ``docker`` access to the vendor container.
"""
