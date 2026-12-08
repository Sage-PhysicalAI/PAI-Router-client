---
title: "HTTP 目录"
description: "列出已授权模型、检查契约并获取机器人形态能力。"
---

目录通过需要身份验证的 HTTPS GET 请求查询，响应为 JSON。先用目录选择模型、准备能力声明，再通过 [WebSocket 会话](session.md)发起推理。

如果用 Python 查询目录，见 [Catalog 辅助类](../sdk/catalog.md)，其中有完整的契约检查示例。

```http
Authorization: Api-Key YOUR_API_KEY
```

## 端点

| 方法与路径 | 响应 |
| --- | --- |
| `GET /v1/whoami` | 当前密钥的身份、绑定信息和可见路由 |
| `GET /v1/models` | `{"models": [...]}`，包含密钥可见的路由 |
| `GET /v1/models?embodiment=ID` | 根据已声明的机器人形态允许列表筛选可见列表 |
| `GET /v1/models/MODEL_ID?embodiment=ID` | 模型详情；标准推理路由还会返回其声明的契约 |
| `GET /v1/embodiments` | `{"embodiments": [...]}`，包含机器人形态卡 |
| `GET /v1/embodiments/ID` | 一张机器人形态卡 |

查询详情和建立 WebSocket 连接时，都要传入本次集成使用的机器人形态 ID。列表接口按已声明的允许列表筛选路由；详情接口即使无法识别传入的形态，也可能返回 `200` 和默认契约。如果不指定形态，详情接口可能采用模型卡上的第一个形态，而会话会使用基础契约。

形态卡描述的是机器人类型。有形态卡不代表你的密钥能访问兼容的路由，兼容的路由也不一定有形态卡。

## 检查密钥 {#check-your-key}

```bash
curl --fail-with-body -H "Authorization: Api-Key ${VLA_MAAS_API_KEY}" "${MAAS_GATEWAY%/}/v1/whoami"
```

将分配给你的 HTTPS 基础 URL 填入 `MAAS_GATEWAY`。响应包含密钥类型 `kind`（`robot`、`tenant` 或 `operator`）和当前可见的路由 ID 列表 `models`。使用机器人密钥时，响应还包含绑定的 `robot_id`；使用租户密钥时，还包含 `tenant`、`key_id`、`status`、`max_sessions` 和 `over_quota`。`robot_id: null` 表示没有绑定固定的机器人 ID。网关能识别租户密钥时，也可能返回暂停状态和空的模型列表。此查询不发送观测，也不检查当前还有没有会话名额。

如果 `whoami` 返回 `404`，或者返回 `401` 而同一个密钥能访问 `GET /v1/models`，网关可能尚未提供此端点。可用 `GET /v1/models` 检查模型访问权限，并向 Baigong 对接人确认机器人 ID。

## 模型字段

模型列表条目包含 `id`、`display_name`、`act`、`embodiments`、`client_sdk`、`revision` 和 `card_rev`。如果响应包含 `live_robots`，该字段表示路由上活跃的标准机器人会话数。这个数不能用来判断剩余容量，也不能确认某个会话已经关闭。部分元数据可能为 `null`，客户端也应接受含有额外字段的响应。

`act: true` 表示路由提供标准推理接口。`act: false` 的路由也可能出现在列表中，详情可省略 `requires` 和 `provides`；使用本 API 时请选择 `act: true` 的路由。`embodiments: null` 表示没有显式允许列表。发送观测前请确认兼容性。标准路由的详情中，请检查：

```json
{
  "requires": {
    "images": {"front": [224, 224], "wrist": [224, 224]},
    "state": ["joint_pos", "gripper"],
    "sensors": {}
  },
  "provides": {
    "space": "joint_pos",
    "fields": ["joint_pos", "gripper"],
    "horizon": 50,
    "control_hz": 30.0
  }
}
```

以上字段只用于说明契约格式，既不适用于所有路由，也不指向已发布的模型。如果网关返回模型卡，可在 `card` 中找到。会话使用的契约以握手为准；会话确定模型元数据之前，目录里的预测时域可能只是暂定值。

如果网关支持自定义相机角色，`requires.images` 中可以列出这些角色。如果契约要求传感器，就用 `requires.sensors` 指定输入通道，例如 `{"wrist_ft": ["force"]}`。机器人在握手中单独声明通道形状，例如 `{"wrist_ft": {"force": [3]}}`。HTTP 详情可能包含空的 `sensors` 映射，而 `server_hello` 会省略未使用的传感器字段。

目录只提供元数据，不包含相机帧或传感器读数。即使 SDK 能解析传感器字段，也要检查分配给你的网关所返回的契约，确认托管路由是否支持传感器。请参阅[兼容性](../models/compatibility.md)和[传感器准备](../guides/sensors.md)。

## 机器人形态字段与错误

机器人形态卡包含 `id`、`dof`、`images`、`state`、`action_spaces`、`field_dims` 和 `action_fields`，以及可选的描述性元数据。支持传感器的网关还会返回 `sensors`，将传感器名称映射到通道形状。布局为空时，不能据此判断某台机器人装了哪些传感器。请声明实际设备，并核对是否满足模型要求。各字段的含义见[兼容性](../models/compatibility.md)。

典型错误包括：缺少密钥或密钥不可用时返回 `401`；无权查看模型详情时返回 `403`；模型未知或缺少形态卡时返回 `404`；网关无法构建所请求的契约时返回 `400`。状态码详情见[错误与关闭代码](errors.md)。网关的 HTTP 错误使用 JSON `error` 字段，二进制推理错误采用另一种格式。
