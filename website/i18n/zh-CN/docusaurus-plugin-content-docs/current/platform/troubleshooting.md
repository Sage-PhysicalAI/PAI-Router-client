---
title: "故障排查"
description: "连接、握手、会话、后端和延迟问题的排查顺序。"
---

先记下发生时间、时区、机器人 ID、模型路由和终端错误原文。连接成功后，`ready` 中的 `session_id` 可帮助平台管理员定位会话。

## 连接与鉴权

在机器人所在电脑打开 Bash，使用[快速开始](getting-started.md)中设置的网关与 Key。以下命令用同一网关的 HTTP(S) 地址核对身份。

```bash
MAAS_GATEWAY_HTTP="${MAAS_GATEWAY/#ws/http}"
curl -i -H "Authorization: Api-Key $VLA_MAAS_API_KEY" "${MAAS_GATEWAY_HTTP%/}/v1/whoami"
robotctl models --gateway "$MAAS_GATEWAY" --all
```

| 现象 | 如何判断与处理 |
| --- | --- |
| TLS 错误、连接超时 | 核对主机、端口、协议、证书及机器人所在网络。未带 Key 请求 `whoami` 收到 HTTP 401，说明已经收到网关回复。 |
| 401 | 用带 Key 的 `whoami` 核对凭据及组织。若在连接 `/act` 时被拒，保留错误正文，再核对绑定 ID 和路由。 |
| 403 | 若模型详情返回 `key not valid for this model`，查这把 Key 的模型允许列表。连接时按正文检查租户状态和绑定的 `robot_id`。 |
| 404 | 核对路由 ID，检查目录的 `act` 字段。仅提供原生协议的路由应连接 `/openpi`。 |
| 429 | 查「配额与设置」和「用量」。并发已满时与负责人核对占用的会话，月额度用尽时联系平台管理员。 |

## 握手失败（4400）

用驱动声明的机型 ID 筛选当前 Key 的路由。在同一终端输入机型，例如 `mock`。

```bash
read -r -p '机型 ID：' MAAS_EMBODIMENT
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --embodiment "$MAAS_EMBODIMENT"
```

`no /act model route …` 表示该 Key 的筛选结果为空，即使命令退出码为 0。可按[无硬件测试](../guides/testing.md)进行本机演练，或请服务方确认该机型的授权路由。

4400 出现在契约校验阶段。按 `error.problems` 修正配置，再建立连接。终端提示 `model needs camera 'wrist'` 时，检查腕部相机角色和实际取图设备。提示 `model outputs 'eef_pose', robot accepts ['joint_pos']` 时，应选驱动支持的路由，或使用已验证的适配器。还应核对自由度、状态宽度和所需传感器通道。

## 重复会话（4409）

同一 `robot_id` 已有活动会话。先与负责人核对正在运行的进程，结束原会话后再连接。每台机器人使用独立 ID。

## 后端不可达（1011）或容量不足（1013）

1011 表示到模型后端的连接失败。1013 可来自网关排空、后端容量不足或会话配额。检查容量和额度，对暂时性故障退避重连，持续出现时将时间和错误正文提交平台。

## 延迟高或 underruns

| 终端摘要 | 查看什么 |
| --- | --- |
| `rtt_p50_ms`、`rtt_p99_ms` | 客户端整次请求的典型往返时间和尾部延迟。 |
| `server_p50_ms` | 网关转换与等待后端的服务端耗时，包含排队和模型处理。 |
| `network_p50_ms` | 每次往返减去该次服务端耗时后取中位数，是网络及客户端开销的估计。 |
| `dropped_rows`、`underruns` | 前者统计过期行，后者统计没有目标可执行的周期。对照实际行数、频率和预取阈值。 |
| `late_tick_pct`、`frame_skew_warnings` | 控制周期超时比例与图像时间偏差告警。核对本机驱动、取图和时钟。 |

网络开销较大时检查链路、代理和带宽，保留模型卡规定的图像尺寸、角色与裁剪方式，按路由支持的编码调整 JPEG 质量。服务端耗时持续较高时请平台检查排队与模型后端。

## 动作方向或幅度异常

在已知姿态和场景下，依次核对设备实测状态、各相机角色的图像、回复首行的目标与单位，以及本机驱动映射。用 `dry_run` 查看 `safety.clamped`，按设备标定核对方向与夹爪量程。发现模型卡定义有误时，请服务方修正。[动作字段与时间](api.md) · [安全与模式](../guides/safety.md)

## 何时联系平台

涉及租户状态、授权路由、动作契约、后端容量或配额时，联系向你交付网关和 Key 的平台管理员。附上组织、网关、路由、机器人 ID、Key ID、时间及时区、执行命令、运行模式和脱敏错误。已建立会话时附上会话 ID。提交前将日志中的密钥替换为 `[已隐藏]`。
