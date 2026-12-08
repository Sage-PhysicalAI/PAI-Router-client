---
title: "消息类型与辅助函数"
description: "使用协议包构建握手消息和观测。"
---

`vla_maas_protocol` 包提供握手数据类、兼容性辅助函数、图像工具和二进制编解码器。观测和动作响应仍使用字典，因为它们包含 NumPy 数组。

## 声明机器人能力

```python
from vla_maas_protocol import RobotHello

hello = RobotHello(
    robot_id="YOUR_ASSIGNED_ROBOT_ID",
    embodiment="YOUR_EMBODIMENT",
    dof=actual_dof,
    images=available_roles,
    state=available_state_fields,
    action_spaces=supported_action_spaces,
    image_encodings=["raw"],
    field_dims={},
    action_fields=["gripper"],
    sensors={},
)
```

按实际接入的机器人和分配给你的契约填写参数。必需参数为 `robot_id`、`embodiment`、`dof`、`images`、`state` 和 `action_spaces`。默认值为 `image_encodings=["raw"]`、`field_dims={}`、`action_fields=["gripper"]`、`sensors={}` 和 `protocol="maas-robot/1"`。

`hello.to_wire()` 返回带有 `type: "robot_hello"` 的字典，`sensors` 为空时会省略该字段。用 `RobotHello.from_wire(msg)` 解析握手消息，用 `hello.problems()` 检查声明。`hello.dim(field)` 返回标准字段的宽度。`hello.sensor_shape(name, channel)` 返回表示通道形状的元组；如果没有声明该通道，则返回 `None`。

相机角色包括标准名称，以及匹配 `^[a-z][a-z0-9_]{0,31}$` 的自定义名称。传感器和通道名也使用同一规则。用 `sensors={"wrist_ft": {"force": [3], "torque": [3]}}` 这样的写法声明传感器通道及其形状，各维度必须是正整数。观测时，把实际读数数组放进 `obs.sensors`。

## 读取服务端要求

`ServerHello` 包含 `model`、`requires: Requirements`、`provides: Provides` 和 `protocol`。`Requirements` 包含 `images`（角色到 `[height, width]` 的映射）、`state`（标准字段名）和可选的 `sensors`（传感器名称到请求通道名称的映射）。例如，`Requirements(sensors={"wrist_ft": ["force"]})` 请求 `force` 通道，其形状由机器人声明。

`Requirements.to_wire()` 会省略空的传感器要求。`Requirements.from_wire(msg)` 和 `ServerHello.from_wire(msg)` 在要求或输出能力中遇到未知键时仍能解析。解析不会逐一校验数值，也无法确认硬件是否兼容。要知道路由是否使用自定义相机或传感器，请看网关握手。SDK 能描述这些输入，实际部署的服务未必会用。

## 验证声明的契约

```python
from vla_maas_protocol import compatibility_problems, obs_problems

problems = compatibility_problems(server, hello)
problems += obs_problems(
    observation, server.requires, hello.dof, hello.field_dims, hello.sensors
)
if problems:
    raise ValueError("; ".join(problems))
```

`compatibility_problems()` 检查机器人声明、必需相机、状态字段和传感器通道、受支持动作空间，以及额外动作能力。`obs_problems()` 检查是否提供了必需的图像和传感器通道、状态向量宽度是否正确、传感器读数是否都是有限值。若要同时检查传感器形状，把声明的形状作为第五个参数传入。

应用仍需检查图像格式、状态数值是否有限、传感器标定、时序、碰撞安全和配置是否适合当前任务。传感器数组应符合声明的形状，并使用有限的 float32 数值。非数值内容可能引发转换异常。请参阅[完整的合成传感器示例](../guides/sensors.md)和[观测参考](../api/observations.md)。

## 编码图像和消息帧 {#encode-images-and-frames}

`resize_with_pad(image, height, width)` 等比缩放图像并填充边缘。`encode_jpeg(image, quality=90)` 返回包含 JPEG 字节的映射。用 `decode_image(value)` 从原始数组或 JPEG 映射获取像素。JPEG 支持需要 Pillow。

自行实现传输时，每条 WebSocket 二进制帧发送一个 MessagePack 映射。消息字段名（如 `type`、`state` 和相机角色）使用 MessagePack **字符串**键。NumPy 风格的数组是嵌套映射，其中四个键都使用 MessagePack **二进制**类型。以下用 Python 写法展示其结构：

```python
{
    b"__ndarray__": True,
    b"data": b"\x00\x00\x80\x3f",  # one little-endian float32 value: 1.0
    b"dtype": "<f4",
    b"shape": [1],
}
```

`data` 存放按行优先顺序排列的连续字节，无需 Base64 编码。`dtype` 用 NumPy dtype 字符串表示，必须和实际数据的字节表示一致。例如，原始 RGB 字节用 `|u1`，小端 32 位浮点数用 `<f4`。`shape` 是维度列表。JPEG 映射的 `enc` 和 `data` 键使用普通字符串，JPEG 内容为二进制字节。

在 Python 中，`packb(obj)` 返回 MessagePack 字节，`unpackb(data)` 将其解码并支持 NumPy。`packb()` 拒绝对象、复数和结构化 NumPy dtype。解码后的数组可能是消息字节的只读视图；需要修改时先调用 `.copy()`。把消息字典直接传给 `request()` 即可，`PolicyClient` 会完成编码。

服务返回错误时，客户端会抛出 `ProtocolError`。可以查看异常的 `code` 和 `problems` 排查原因。`stop` 会作为正常响应返回，应用需单独处理。请参阅[错误](../api/errors.md)和[观测](../api/observations.md)。
