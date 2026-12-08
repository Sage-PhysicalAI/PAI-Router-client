# vla-maas-protocol

Message types, vocabulary and MessagePack codec of the VLA MaaS standard Robot
protocol (`maas-robot/1`). Both the robot client (`vla-maas-robot`) and the
cloud gateway depend on this package and on nothing of each other.

```bash
pip install ./packages/vla-maas-protocol          # numpy + msgpack only
pip install "./packages/vla-maas-protocol[jpeg]"  # adds Pillow for JPEG images
```

The language-neutral specification is
[spec/robot_protocol.md](spec/robot_protocol.md).

Version 0.2 adds, within `maas-robot/1` and compatible both ways with 0.1
peers: custom camera roles beyond the standard seven, and sensors
(`robot_hello.sensors`, `requires.sensors`, `obs.sensors`); see
[Custom cameras and sensors](spec/robot_protocol.md#custom-cameras-and-sensors).

```python
from vla_maas_protocol import RobotHello, ServerHello, compatibility_problems, packb, unpackb
```

Tests run without the rest of the repository:

```bash
pip install "./packages/vla-maas-protocol[test]"
pytest packages/vla-maas-protocol/tests
```
