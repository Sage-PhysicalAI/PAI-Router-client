---
title: "模型与配额"
description: "模型路由、模型卡、动作块、配额，以及控制台「模型」页的说明。"
---

## 模型路由

连接时填写模型路由 ID。平台管理员通过路由指定以下信息。

- 使用哪个 checkpoint 和模型类型；
- 允许哪些机器人类型；
- 使用哪套 `/act` 动作契约；
- 后端副本和当前 revision。

使用[快速开始](getting-started.md)中设置的网关和租户 Key 查询。默认目录列出此 Key 可用的标准 `/act` 路由。查看所有授权路由可加 `--all`。从列表选择适合当前机型的 ID，再查该路由详情。

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

```bash
read -r -p '要查看的路由 ID：' MAAS_MODEL
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

同一 checkpoint 可有多条路由，分别服务不同机型、客户端或动作契约。

## 模型卡

标准机器人路由的模型卡给出以下契约。列表中 `card` 是标识，详情中可读取模型卡内容。

- 需要的相机角色和图像尺寸；
- 状态字段和传感器通道；
- 动作空间（`joint_pos`、`eef_pose` 等）和动作段；
- 绝对动作或增量动作；
- `control_hz` 和 horizon；
- 支持的机器人类型。

以 FR3 路由为例，`requires.images.wrist` 给出腕部画面的目标高和宽，`requires.state` 要求末端位姿与夹爪。六轴 mock、FR3 和仿真 Panda 使用不同的动作契约。标有「仅仿真」的 `libero_panda` 路由可声明 `libero_osc`，应向服务方确认任务、归一化范围、各维顺序、夹爪方向和步进频率。

用 `robotctl check` 比对配置和模型要求。相机角色、自由度或动作空间校验失败时，握手返回 4400。图像与返回动作的实例见 [API 参考](api.md)。

## 控制台的「模型」页

用户控制台的「模型」页有两块内容，都只作用于当前组织。

**上层调度模型 API** 用于拆分长程任务。直接用 `robotctl run` 调用模型只需组织网关和租户 Key。调度默认使用书生·端砚的 OpenAI-compatible 接口。地址已预填为
`https://discovery-api.intern-ai.org.cn/v1`，模型默认 `intern-s2`。在
[端砚控制台](https://discovery.intern-ai.org.cn/docs/userCenter/api-key)创建 API Key，
填入后启用即可。未启用时，编排器使用平台默认的 planner。也可以把地址和模型
换成其他 OpenAI-compatible 服务。只收文本的模型（如 `Atria-Dawn`、`glm-5.3`）会自动
关闭场景图。组织所有者、组织管理员和平台管理员可以修改设置。已保存的 API Key 支持替换或清除，密钥值保持隐藏。

**可用子模型**列出当前组织可用的公共模型和自定义模型。点击公共模型可查看名称、描述、模型类型、支持机型、调用路由与模型卡 YAML；公共模型信息只读。点击自定义模型可查看配置，有管理权限时可修改。

模型卡 ID 不一定等于调用时使用的路由名。使用当前 Key 查询网关目录，按机型筛选，并在详情中核对契约和 `backends_up` 健康副本数。历史用量与实时视图中的已结束会话反映的是当时的调用；验证当前能否推理，需要本次握手和动作回复。

## `/act` 与 `/openpi`

| 接口 | 适合 | 行为 |
| --- | --- | --- |
| `/v1/robot/<model>/act` | 标准机器人客户端 | 网关做观测/动作换算，机器人使用与模型无关的协议 |
| `/v1/robot/<model>/openpi` | 原生 OpenPI 客户端 | 网关只做路由和转发，帧格式由客户端和模型约定 |

`robotctl check/run` 使用 `/act`。仅提供原生 OpenPI 接口的路由按 `/openpi` 契约接入。

## 动作块与延迟

模型返回一段时间内的动作块，机器人控制环按 `control_hz` 执行，并在剩余动作行数低于
`prefetch_threshold` 时请求下一块。

供给是否充足取决于：

```text
往返延迟 < prefetch_threshold / control_hz
```

以 30 Hz 为例，有 20 行可执行目标时，可覆盖约 667 ms。实际预算取决于每块返回的行数、到达时间和剩余目标。用 `rtt_p99_ms` 查看较慢的往返，`dropped_rows` 统计已过期的行，`underruns` 统计队列没有可执行行的周期。服务端与网络时间的读法见[故障排查](troubleshooting.md)。

平台可将多个机器人的请求合批处理，客户端按同一协议发送请求。

## 配额

平台可能限制：

- 每租户并发会话数；
- 每月请求数；
- 每把 key 的模型范围；
- 每把 key 绑定的 `robot_id`。

在「配额与设置」查看并发与月度上限，在「用量」按 Key、路由及 UTC 日期核对消耗。需要提高配额时联系平台管理员。

## 自定义模型接入

你也可以接入本组织自己的 OpenAI / Anthropic 模型 API，配置机器人与模型卡 YAML，
再通过 MaaS-client 指定调用，或加入自动选模候选。公共模型与自定义模型在卡片内标识，
自定义配置只对当前组织可见。

完整操作步骤、可复制的 YAML 示例、字段说明、接口数据格式和客户端调用方法，见
[自定义模型接入](custom-models.md)。文档目录中也可直接打开同名标签。
