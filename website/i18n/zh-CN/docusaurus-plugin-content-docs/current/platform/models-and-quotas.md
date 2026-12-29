---
title: "模型与配额"
description: "模型路由、模型卡、动作块、配额，以及控制台「模型」页的说明。"
---

## 模型路由

连接时填写模型路由 ID。路由指定 checkpoint、模型类型、`/act` 契约、后端副本和当前版本。

使用[快速开始](getting-started.md)里的网关和租户 Key 查询。默认列出当前 Key 可用的标准 `/act` 路由。加 `--all` 可查看所有授权路由。选择一条候选路由，打开详情核对设备能力。

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

```bash
read -r -p '要查看的路由 ID：' MAAS_MODEL
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

同一个 checkpoint 可以提供多种调用配置。多种机器人也可以使用同一条路由。

## 模型卡

路由详情里的 `card` 描述模型接口。对照[模型卡示例](custom-models.md#model-card)检查以下内容。

- `io.images` 列出必需的相机角色。固定尺寸按高、宽填写。`size: any` 保留各视角的输入尺寸，每张图像最多 1,166,400 像素。
- `io.state` 和 `io.action.layout` 按顺序声明字段与维度。核对动作空间、坐标系、控制频率和动作块长度。
- `adapter` 描述网关与上游服务之间的转换，例如相机键名、位姿格式和夹爪范围。
- 公共模型的 `support_embodieds` 只记录历史接入机型。未列出的机型，只要符合契约且有调用权限，也可以连接。实机效果仍需验证。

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

**可用子模型**列出当前组织可用的公共模型和自定义模型。公共模型只读。Dream-1 和 Wall-X 各有一张展示卡，可在「调用配置」中切换路由和对应的模型卡 YAML。SageVLA-A2 的两款微调模型各自展示。有管理权限时可编辑组织的自定义模型。

模型卡 ID 可能与路由 ID 不同。将所选配置的路由 ID 填入 `gateway.model`，查询该路由的契约和 `backends_up` 健康副本数，再通过握手和动作回复确认本次推理。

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
