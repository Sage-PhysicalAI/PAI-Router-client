---
title: "API 参考"
description: "Baigong 数据面的 HTTP 与 WebSocket 接口、鉴权、错误码和配额。"
---

## 地址与鉴权

用控制台账号登录「接入设置 → API 设置」，取得当前组织的网关地址。HTTP 查询使用网关的 HTTP(S) 基址，推理会话使用同一网关的 WS(S) 地址。保留网关的主机、端口和路径前缀。

在[快速开始](getting-started.md)的 Bash 终端中运行以下命令。它将已填写的网关地址转换为 HTTP(S) 基址，供本页的 `curl` 使用。

```bash
MAAS_GATEWAY_HTTP="${MAAS_GATEWAY/#ws/http}"
MAAS_GATEWAY_HTTP="${MAAS_GATEWAY_HTTP%/}"
```

使用租户 API Key 访问数据面。下面示例使用 `Authorization: Api-Key …`，同一把租户 Key 也可使用 `Authorization: Bearer …`。

## HTTP 接口

### 当前身份

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/whoami"
```

返回 key 的类型、租户、绑定的 `robot_id` 和可用模型。

### 模型目录

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/models"
```

每个模型包含：

| 字段 | 含义 |
| --- | --- |
| `id` | 路由名，连接 `/act` 或 `/openpi` 时使用 |
| `checkpoint`、`model_type` | 当前路由的模型标签 |
| `revision` | 当前模型版本，在线替换后会变化 |
| `card`、`card_rev` | 使用的模型卡及契约版本 |
| `embodiments` | 支持的机器人类型；为空表示没有限制 |
| `act` | 是否提供标准 `/act` 接口 |
| `backends`、`backends_up` | 后端数量和健康数量 |

从返回列表取路由的 `id`。先在 Bash 运行 `read -r -p '路由 ID：' MAAS_MODEL`，再查看详情。列表中的 `card` 是卡片标识，详情中的 `card` 是模型卡对象。

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/models/$MAAS_MODEL"
```

返回模型卡、需要的相机角色和状态字段，以及 `/act` 提供的动作空间、horizon 和
`control_hz`。

按机型过滤可用 `/v1/models?embodiment=piper`。HTTP 200 和空列表表示该 Key 此次筛选无匹配；查询不存在的路由 ID 可返回 404。CLI 默认列出标准路由，`robotctl models --gateway "$MAAS_GATEWAY" --all` 同时列出原生路由。

### 机型目录

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/embodiments"
```

机型卡描述 DOF、可执行动作空间、可上报状态、相机角色和机器人端 SDK。

## 标准机器人协议（`/act`）

```text
wss://gw.baigong.shlab.org.cn/v1/robot/<model>/act?robot_id=<id>[&embodiment=<type>]
```

连接后：

1. 网关发送 `server_hello`，说明模型需要和提供的契约；
2. 机器人发送 `robot_hello`，声明 DOF、相机、状态、动作空间和传感器；
3. 兼容时网关返回 `ready`，其中包含 `session_id`、`revision`、`checkpoint`、
   `model_type` 和 `card_rev`；
4. 客户端发送一帧 `obs`，按回复的 `type` 处理 `actions`、`stop` 或 `error`。
5. `reset` 重置有状态模型，`episode_result` 上报回合判定。

### 一帧里放哪些图像和状态

读 `server_hello.requires`。把同一时刻的多路图像按角色放进**同一条** `obs.images`。每个角色绑定实际相机，原始 RGB 图像使用 `uint8[高,宽,3]`，按模型约定准备视角、朝向、裁剪和尺寸。`state` 只需提供模型要求的实测状态。以下是两种路由契约示例，实际请求以本次握手为准。

| 路由示例 | `requires.images` 角色及尺寸（高 × 宽） | `requires.state` |
| --- | --- | --- |
| Dream-1 · `dream1_arx_lift2` | `front`、`wrist_left`、`wrist_right`，各 224 × 224 | `joint_pos`、`gripper` |
| FR3 · `pokeaurora_fr3` | `wrist`，360 × 640 | `eef_pose`、`gripper` |

下面是已建立 FR3 会话时的 Python 字段示意。三个数组取自本机设备。SDK 负责 MessagePack 编码。Dream-1 的三路图像同样放入 `images`，键使用表中的角色；`video.overhead` 等原生键由网关映射。若握手还要求传感器，在 `sensors` 中填入要求的通道。

```python
obs = {
    "type": "obs", "seq": seq, "t": observation_time, "episode_id": episode_id,
    "instruction": instruction,
    "images": {"wrist": wrist_rgb},
    "state": {"eef_pose": measured_pose, "gripper": measured_opening},
}
reply = client.request(obs)
```

### 如何解读回复

收到 `actions` 时用 `seq`、`t_obs` 对上观测的序号和单调时钟时间 `t`。读取 `space`、`mode`、`control_hz` 与各数组的**实际行数**。同一行表示同一时刻的目标。执行前核对各字段行数、有效值、设备限位和时效。

| 回复示例 | 返回数组 | 含义 |
| --- | --- | --- |
| 六轴本机测试网关，30 Hz | `joint_pos (10,6)`、`gripper (10,1)` | 每行给出六个绝对关节角（rad）和一个开度。第 2 行对应 `t_obs + 1/30 s`。 |
| FR3 线上单帧，30 Hz，合成输入 | `eef_pose (40,7)`、`gripper (40,1)` | 每行是基座系中的绝对位姿（xyz 米、四元数 xyzw）和开度（0 闭合，1 张开）。这次验证了动作回复。 |

收到 `stop` 时清空待执行目标、保持并结束当前回合。收到 `error` 时记录原因，使用 `PolicyClient` 的程序通过异常处理该回复。专用仿真动作按其路由契约解读。

站内[协议](../api/session.md)给出握手时序和字段。客户仓库中的 `packages/vla-maas-protocol/spec/robot_protocol.md` 是协议规范，`docs/sdk/policy-client.md` 提供单帧调用参考。在线运行时可在[实时视图](live-view.md)核对最近发出的观测。

## 原生 OpenPI（`/openpi`）

```text
wss://gw.baigong.shlab.org.cn/v1/robot/<model>/openpi
```

原生 OpenPI 客户端使用这个地址。网关按会话选择后端并原样转发帧。按该路由提供的原生客户端、鉴权方式、观测键和动作列约定收发数据。

## 错误码

HTTP 升级或普通请求：

| 状态码 | 含义 |
| --- | --- |
| 400 | 缺少或非法 `robot_id` |
| 401 | 缺少 key，或 key 无效/已吊销 |
| 403 | 租户停用、模型不在允许列表，或 key 绑定了其他 `robot_id` |
| 404 | 模型不存在，或模型没有 `/act` adapter |
| 429 | 并发会话或月请求配额用完 |
| 503 | 网关正在 drain，或路由暂时没有可用后端 |

WebSocket 关闭码：

| 关闭码 | 含义 |
| --- | --- |
| 4400 | 机器人与模型卡不兼容，`error.problems` 列出原因 |
| 4401 | 会话中途 key 被吊销或租户被停用 |
| 4409 | 同一 `robot_id` 已有另一个会话 |
| 1008 | 建立会话时 key 已失效或权限被收回 |
| 1011 | 模型后端不可达 |
| 1013 | 网关 drain、没有后端容量，或建立会话时触发配额 |

遇到 1011 或 1013，先核对后端、容量或配额，暂时性故障按退避策略重连。遇到 4400，按 `error.problems` 核对机型、自由度、相机和动作空间，修正配置后再连接。[故障排查](troubleshooting.md)

## 配额与并发

租户和 key 可能配置：

- 最大并发会话数；
- 每月请求总数；
- key 数量；
- 可使用的模型列表；
- key 绑定的 `robot_id`。

配额在数据面本地校验。超出时返回 429 或关闭码 1013。用量按 key、模型和 UTC 日期统计。
