---
title: "建立推理会话"
description: "验证 WebSocket 身份并交换模型与机器人能力。"
---

通过以下端点建立标准推理会话：

```text
wss://YOUR_SUPPLIED_SERVICE_HOST/v1/robot/<model>/act?robot_id=<id>&embodiment=<embodiment>
```

用分配给你的服务地址、模型路由和机器人标识替换相应占位符。`robot_id` 必填，长度为 1–64 个字符，只能使用 ASCII 字母、数字、点、下划线和连字符。在 `embodiment` 中填写机型 ID。模型路由标识使用字母、数字、点、下划线和连字符。

在 WebSocket 升级请求中加入 `Authorization: Api-Key YOUR_API_KEY` 请求头。网关会在收到推理消息之前验证身份。不要把密钥放在观测或查询字符串中。

## 握手顺序

1. 服务发送 `server_hello`，包含 `protocol`、`model`、`requires` 和 `provides`。
2. 发送包含机器人实际能力及 `protocol: "maas-robot/2"` 的 `robot_hello`。
3. 等待 `ready` 后再发送观测。

`robot_hello` 中的机器人 ID 必须等于 URL 中的 `robot_id`。如果 URL 中指定了机器人形态，也必须与握手中的值一致。如果声明不兼容，网关会返回 `error`，然后以代码 `4400` 关闭连接。收到契约后要及时发送声明。遇到超时或传输故障，连接可能直接关闭，不返回二进制错误。

如果直接实现通信协议，可参考以下两条消息的格式，填入实际路由和机器人的值。

```python
# service -> robot
{
    "type": "server_hello",
    "protocol": "maas-robot/2",
    "model": "example_route",
    "requires": {"images": {"front": [224, 224]}, "state": ["joint_pos", "gripper"]},
    "provides": {
        "space": "joint_pos", "fields": ["joint_pos", "gripper"],
        "horizon": 10, "control_hz": 30.0,
    },
}
# robot -> service
{
    "type": "robot_hello",
    "protocol": "maas-robot/2",
    "robot_id": "example_robot",
    "embodiment": "example_embodiment",
    "dof": 6,
    "images": ["front"],
    "state": ["joint_pos", "gripper"],
    "action_spaces": ["joint_pos"],
    "image_encodings": ["raw"],
    "field_dims": {"gripper": 1},
    "action_fields": ["gripper"],
}
```

若机器人上报或执行末端位姿，请在驱动中核对[坐标约定](../models/compatibility.md)。握手只检查接口能力。

ready 消息的形式如下：

```python
{
    "type": "ready",
    "session_id": "...",
    "inference_timeout_s": 5,
    # Optional metadata may also be present:
    "revision": "...",
    "card_rev": "...",
    "checkpoint": "...",
    "model_type": "...",
}
```

请保留已知元数据用于诊断，并忽略未知键。部分可选值可能为 `null`。

网关通过 `inference_timeout_s` 下发当前模型的推理超时，单位为秒。网关优先采用显式配置的 `request_timeout_s`。未配置时，带 `llm` 或 `cloud_api` 标签的模型默认 30 秒，其他模型默认 5 秒。SDK 接受大于 0 且不超过 300 的数值。字段缺失或无效时回退到 5 秒。客户端显式设置的 `request_timeout_s` 优先于网关下发的值，仅对本地等待生效。

## 协商可选输入

`requires.images` 列出相机角色和所需尺寸；`requires.state` 列出标准状态字段。如果契约需要传感器，`requires.sensors` 会列出每个传感器所需的通道。机器人在 `robot_hello.sensors` 中声明通道形状。这些传感器输入不会改变可用动作空间。请参阅[消息辅助函数](../sdk/messages.md)和[传感器读数](../guides/sensors.md)。

`PolicyClient.connect()` 会在握手中声明全部相机角色，包括自定义角色。机器人必须提供每个必需的视角，额外视角和角色顺序不影响匹配。`PolicyClient.request()` 只发送当前模型需要的图像和历史帧。

客户端只声明 `requires.sensors` 要求的传感器，通道布局沿用原声明。此后的观测中，高层 `Robot` 封装只发送所需的通道。直接使用 `PolicyClient.request()` 时，由应用自行构建观测映射。

想确认托管路由是否接受自定义相机角色或传感器输入，请查阅分配给你的网关所返回的契约。仅凭 SDK 支持这些功能，无法判断路由是否接受对应输入。

## 消息帧与会话生命周期

每个二进制 WebSocket 帧包含一条 MessagePack 映射。在 Python 之外构建消息帧时，请使用[数组编码](../sdk/messages.md#encode-images-and-frames)传输像素和数值数组。握手后，每发一条消息都要等到回复。当前 Python SDK 一次只处理一个请求；等回复时不要发送下一条观测，也不要发送 reset。

一个机器人 ID 只能有一个活动会话。使用租户密钥时，只在同一租户内检查 ID 是否重复。如果重复连接通过了权限和配额检查，网关会以 `4409` 关闭该连接。连接失败或关闭并不等于硬件收到了停止信号。停止和保持操作由本地控制器按经过验证的方式执行。

用 `reset` 请求重置策略。用 `episode_result` 记录当前会话中这一回合的结果，`success` 取布尔值。下面前两行分别是这两种请求，最后一行是它们通常收到的回复：

```python
{"type": "reset"}
{"type": "episode_result", "success": True}
{"type": "ok"}
```

收到重置确认只表示后端已回复。是否支持重置、是否有策略状态需要清除，都取决于具体路由。这些消息不会使机器人回零或移动执行器。自动握手处理请参阅 [SDK 方法](../sdk/policy-client.md)，失败代码请参阅[错误](errors.md)。
