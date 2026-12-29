---
title: "快速开始"
description: "从 tenant API key、数据面地址到第一个 dry_run 请求的完整路径。"
---

本节从已有的 MaaS-client 仓库开始。在开发机上验证 Key、查找与机器人匹配的路由。有兼容的 `mock` 路由时，可以用模拟机械臂向组织网关发送观测并接收动作。

## 1. 准备 Key 和网关地址

在[接入设置](https://pai-router.shlab.org.cn/setup)选择当前组织，打开「API 设置」取得网关地址。已有 Key 可直接使用，新 Key 在创建时复制保存。在同一个 Bash 终端分别执行以下命令，按提示输入组织网关地址和 Key。

```bash
read -r -p '组织网关地址：' MAAS_GATEWAY
```

```bash
read -rs -p '租户 API Key：' VLA_MAAS_API_KEY
```

```bash
export VLA_MAAS_API_KEY
```

## 2. 安装 MaaS-client

在包含 `Makefile` 和 `packages/` 的客户端仓库根目录执行以下命令。此安装方式使用 Make、uv 和 Python 3.12。MaaS-client 可在普通 CPU 机器上运行，`jpeg` 用于图像缩放和 JPEG 编码。ARX X5 的厂商驱动使用 Python 3.11，见[机器人接入](robot-setup.md)。

```bash
make install EXTRAS=jpeg
source .venv/bin/activate
robotctl --help
```

## 3. 核对身份和模型目录

```bash
robotctl whoami --gateway "$MAAS_GATEWAY" --json
robotctl models --gateway "$MAAS_GATEWAY"
```

核对 `tenant`、`status` 和 `robot_id`。Key 已绑定机器人时，后续配置使用返回的 `robot_id`；未绑定时，为测试机器人选一个独立 ID。默认目录列出该 Key 可以使用的标准 `/act` 路由。加 `--all` 可同时查看原生 OpenPI 路由。

## 4. 为模拟机械臂选择路由

查看上一步的候选路由详情。例如，如果列表中有 `pi05_mock`，运行以下命令。其他路由请替换为列表里的实际 ID。

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model pi05_mock
```

默认模拟臂提供 `front` 和 `wrist` 两路相机、6 维关节位置和 1 维夹爪状态，接受关节位置及夹爪控制。核对路由的 `requires` 和 `provides`，再用下文的 `robotctl check` 验证握手。

- **查到匹配路由。** 分别输入该行开头的路由 ID 和上一步确认的机器人 ID，然后生成配置。
- **没有匹配路由。** 在仓库根目录运行 `make demo`，可按[无硬件测试](../guides/testing.md)验证本机收发。需要验证线上动作时，向服务方提供组织、机型与任务，确认授权路由及匹配的观测样例。客户仓库的 `docs/tutorials/maas-101.md` 提供六轴 Piper 录制观测及单帧脚本，适用于其指定的 Piper 契约。

```bash
read -r -p '匹配的 mock 路由 ID：' MAAS_MODEL
```

```bash
read -r -p '机器人 ID：' MAAS_ROBOT_ID
```

```bash
ROBOT_YAML="robots/$MAAS_ROBOT_ID.yaml"
robotctl init --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" \
  --robot-id "$MAAS_ROBOT_ID" --driver mock --mock-cameras \
  --out "$ROBOT_YAML" --check-model
```

手动配置时也可先用 `mkdir -p robots` 创建目录，把 `packages/vla-maas-robot/robots/mock.yaml` 复制到新文件 `"$ROBOT_YAML"`，再填入相同的 `gateway.url`、`gateway.model` 和 `robot_id`。

## 5. 握手并接收动作

先打开当前组织的[实时视图](live-view.md)。运行以下命令，核对本机检测、线上握手和动作回复。

```bash
robotctl selftest --robot "$ROBOT_YAML"
robotctl check --robot "$ROBOT_YAML"
robotctl run --robot "$ROBOT_YAML" --instruction "hold current pose" \
  --mode dry_run --max-steps 60
```

## 6. 读取结果

| 要确认什么 | 在哪里看 |
| --- | --- |
| 网关接受该机型和模型路由 | `check` 打印握手结果，包括会话 ID 和模型版本。 |
| 模型返回动作 | `run` 摘要中 `inferences` 大于 0。一次运行可以包含多次推理。 |
| 动作是否下发 | `commands_sent` 是发给驱动的常规动作命令数。`dry_run` 只做换算和安全过滤，该值为 0。 |
| 任务是否完成 | `success` 记录回合判定。`null` 表示本次未提供判定。 |

例如，SDK 本机演练的一次摘要为 `ticks=60`、`inferences=12`、`commands_sent=0`。线上运行可在「用量」按本次 Key、路由和 UTC 日期核对请求数。窗口中的图像来自最近上传的观测。输入和动作字段见 [API 参考](api.md)，延迟与排查步骤见[故障排查](troubleshooting.md)。
