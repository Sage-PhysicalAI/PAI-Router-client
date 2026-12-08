---
title: "准备传感器读数"
description: "声明具名传感器通道，发送指定形状的浮点数组，并验证分配的输入契约。"
---

接入传感器前，先查看实际网关返回的模型契约。如果模型需要力、力矩或触觉等非相机测量，就把这些读数作为传感器输入。安装支持传感器的 SDK 不会让现有路由自动接收传感器读数。示例使用合成数据，不对应任何已发布的传感器模型。

## 区分能力声明与读数

`RobotHello.sensors` 声明机器人能发送的读数：在每个传感器名称下，列出通道名称和各通道的数组形状。例如，`{"wrist_ft": {"force": [3], "torque": [3]}}` 声明了两个向量通道。名称必须匹配 `^[a-z][a-z0-9_]{0,31}$`；维度使用正整数，标量通道使用单元素数组。

`server.requires.sensors` 指定模型读取的通道，例如 `{"wrist_ft": ["force"]}`。这里没有规定数组形状，也不包含读数。把数组放在 `obs.sensors` 中，形状与机器人自己的声明一致。数组使用有限的 float32 数值，单位、轴顺序、标定和时序按模型契约约定。例如，力可能以牛顿为单位，力矩可能以牛顿米为单位；仅凭通道名无法确定这些约定。

只发送请求的通道。高层 [Robot API](../sdk/robot.md) 会从已配置的传感器中选出所需通道。如果应用直接用 `PolicyClient.request()`，就要自行构建通道映射。模型未请求传感器时，请省略 `sensors`。传感器通道是模型输入；标准状态字段和动作空间仍保留原有含义。

## 在本地验证合成观测

运行这个程序可以检查消息构建，无需建立连接或控制硬件。示例中的数组都是合成数据。只有实际契约要求这些输入时，才用经过验证的实测数据替换。

```python
import time

import numpy as np
from vla_maas_protocol import (
    Provides, Requirements, RobotHello, ServerHello,
    compatibility_problems, obs_problems,
)

hello = RobotHello(
    robot_id="example-robot",
    embodiment="example_arm",
    dof=6,
    images=["front", "side_2"],
    state=["joint_pos", "gripper"],
    action_spaces=["joint_pos"],
    sensors={"wrist_ft": {"force": [3], "torque": [3]}},
)
server = ServerHello(
    model="example_sensor_policy",
    requires=Requirements(
        images={"front": [224, 224], "side_2": [96, 128]},
        state=["joint_pos", "gripper"],
        sensors={"wrist_ft": ["force"]},
    ),
    provides=Provides(
        space="joint_pos", fields=["joint_pos", "gripper"],
        horizon=4, control_hz=10.0,
    ),
)
observation = {
    "type": "obs",
    "seq": 0,
    "t": time.monotonic(),
    "episode_id": "synthetic-example",
    "instruction": "inspect the scene",
    "images": {
        "front": np.zeros((224, 224, 3), dtype=np.uint8),
        "side_2": np.zeros((96, 128, 3), dtype=np.uint8),
    },
    "state": {
        "joint_pos": np.zeros(6, dtype=np.float32),
        "gripper": np.array([0.5], dtype=np.float32),
    },
    "sensors": {"wrist_ft": {"force": np.zeros(3, dtype=np.float32)}},
}
problems = compatibility_problems(server, hello)
problems += obs_problems(
    observation, server.requires, hello.dof, hello.field_dims, hello.sensors
)
if problems:
    raise ValueError("; ".join(problems))
print("Synthetic declaration and observation passed the protocol checks.")
```

`obs_problems()` 的第五个参数用于与已声明的传感器形状比较。这个函数还会检查必需的传感器是否齐全，读数是否有限。传感器标定、状态数值是否有限、图像是否有效以及采集数据是否过期，都要另外检查。发送前先验证设备输出：传感器数据若不是数值，转换时可能抛出异常。

## 连接测量源

使用高层客户端时，可在[机器人配置文件](../sdk/robot-file.md)中配置传感器，或将传感器对象传给 `Robot`。后台读取器在收到样本时打上时间戳。适配器只发送读数，不发送各传感器的时间戳；控制循环也不检查样本是否过期。因此，需要在本地检查样本是否过期、各路数据是否同步。如果设备提供采集时间，就用设备的时间戳。自行实现传感器请参阅[插件](plugins.md)，连接前的测试请参阅[本地检查](testing.md)。

更新后的客户端仍兼容不使用传感器的契约。如果契约要求传感器，SDK 和网关必须都支持这些字段；请参阅[会话协商](../api/session.md)。
