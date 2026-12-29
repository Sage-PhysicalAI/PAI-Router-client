---
title: "发送观测"
description: "obs 消息帧中的图像、状态、传感器、指令、标识和时序字段参考。"
---

收到 `ready` 后，把观测作为一个 MessagePack 映射发送。使用 `PolicyClient` 时，直接把字典传给 `request()`，SDK 会负责二进制编码。

```python
observation = {
    "type": "obs",
    "seq": 17,
    "t": observation_time,
    "episode_id": episode_id,
    "instruction": "pick up the red cube",
    "images": images_by_role,
    "state": measured_state,
}
reply = client.request(observation)
```

这些值由应用提供。要发送哪些字段、数组应是什么形状，都以当前会话的契约为准。

## 字段

| 字段 | 含义 |
| --- | --- |
| `type` | 必须为 `"obs"` |
| `seq` | 应用序列标识，由 `actions` 响应原样返回 |
| `t` | 机器人侧的单调时钟时间，单位为秒，以 `t_obs` 原样返回 |
| `episode_id` | 应用用于关联记录的回合标识 |
| `instruction` | 任务指令字符串 |
| `images` | 以必需的相机角色为键，值为原始数组或包含 JPEG 字节的映射 |
| `state` | 必需协议字段名到数值向量的映射 |
| `sensors` | 会话请求传感器时必填：传感器名 → 通道名 → 符合声明形状的数组 |
| `extra` | 可选扩展映射；此处未定义通用客户行为 |

建议在同一次应用会话内使用单调递增的整数 `seq`。服务会原样返回该值，但不检查发送顺序，也不会去掉重复的观测。`seq` 不是幂等键。

填写 `t` 时要用调度器使用的同一单调时钟，例如 `time.monotonic()`。它不是 Unix 时间戳，不要拿它与服务所在机器的系统时间比较。如果相机图像和状态的采样时刻略有差异，分别记录两者距采样时刻过去了多久，便于排查问题。

## 图像和状态值

原始图像是 RGB 顺序的 `uint8[H, W, 3]`。JPEG 值为 `{"enc": "jpeg", "data": jpeg_bytes}`。按路由约定预处理各相机的图像，使尺寸符合 `server_hello` 要求的 `[H, W]`。网关可能会缩放尺寸不符的图像，是否符合训练时的视角仍需检查。每个必需状态值均为一维向量，单位和宽度见[机器人状态](../guides/state.md)。 如果请求的尺寸为 `any`，保留各视角原始尺寸，每帧最多 1,166,400 像素。

服务会检查图像是否齐全、状态向量的宽度是否正确，也可能拒绝无法转换的观测。应用端还必须确认状态数值有限、图像格式正确、采样同步，并核对物理量是否符合约定。缺少必需字段或状态宽度不符时，服务会返回 `bad_obs`。即使数组形状正确，也要确认观测与预期场景一致。请参阅[相机准备](../guides/cameras.md)和[录制数据示例](../examples/recorded-observation.md)。

## 传感器读数

如果会话需要传感器读数，把读数放在 `sensors` 中。例如，声明了 `RobotHello.sensors={"wrist_ft": {"force": [3], "torque": [3]}}` 的机器人，可通过以下数据满足 `server.requires.sensors={"wrist_ft": ["force"]}`：

```python
observation["sensors"] = {
    "wrist_ft": {"force": np.asarray(measured_force, dtype=np.float32)},
}
```

这里的 `np` 是 NumPy。由应用在 `measured_force` 中提供三个实测值，单位和轴顺序以分配给你的契约为准。握手里的形状列表用来描述数组，观测里要发实际的数值数组。只发送模型要求的通道；如果模型不需要传感器，省略 `sensors`。传感器输入不会向 `state` 或返回的动作添加字段。

支持传感器的网关会检查必需通道是否存在、形状是否符合声明，以及数值是否有限。缺少通道、形状不符或读数不是有限数时，网关会返回 `bad_obs`。格式错误的非数值内容还可能导致转换异常或连接失败。发送前先在本地检查读数：除了数组形状，还要核对单位、标定和采集时序是否符合约定。

能否使用传感器，取决于分配给你的网关返回的契约。[准备传感器读数](../guides/sensors.md)有完整的本地验证示例，其中未列出正在运行且支持传感器输入的模型。
