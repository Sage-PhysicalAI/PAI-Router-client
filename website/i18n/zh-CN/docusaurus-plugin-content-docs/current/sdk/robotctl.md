---
title: "robotctl"
description: "通过命令行检查组件、测试机器人配置，并运行客户端回合。"
---

`vla-maas-robot` 包会将 `robotctl` 安装到 Python 环境中。运行命令前请激活该环境。使用 `robotctl --help` 或 `robotctl <command> --help` 查看选项。CLI 与 [`Robot`](robot.md) 使用相同的组件和控制循环。

## 从模拟配置文件开始

保存[机器人配置文件参考](robot-file.md)中的完整 `mock.yaml`。先列出已安装的组件类型，再在本机检查这份配置：

```bash
robotctl plugins
robotctl plugins --json
robotctl selftest --robot mock.yaml
```

`plugins` 报告组件类型名称及其来源，不打开设备。`selftest` 会打开配置中的驱动、相机和传感器，不连网关也能检查组件接口。示例配置里的组件都是模拟的。如果换成真实机器人的配置，检查时就会打开文件中指定的设备。

在第一个终端启动本地模拟网关：

```bash
robotctl mock-gateway --image front:224x224 --sensor wrist_ft:force --port 9000
```

在第二个终端中激活相同的环境，然后运行：

```bash
robotctl check --robot mock.yaml
robotctl run --robot mock.yaml --instruction 'hold the current pose' --max-steps 30 --mode dry_run
```

完成后使用 Ctrl+C 停止模拟网关。`check` 打开本地组件并完成网关握手，不发送观测。`run` 为每个回合打印一条 JSON 摘要。模拟回合正常结束时，摘要会显示 `commands_sent: 0`、至少一次推理和 `stopped: null`。模拟网关返回的位姿保持目标不能用来评估模型质量。如果想在一个脚本里启动和关闭模拟网关，可以参考[集成测试](../guides/testing.md)。

如果路由使用传感器，`check` 打印的是机器人已配置的通道。要看模型要求哪些通道，请在[模型详情](../api/catalog.md)或 `Robot.connect()` 返回的 `ServerHello` 中查找 `requires.sensors`。

## 命令与常用选项

| 命令 | 用途与选项 |
| --- | --- |
| `plugins` | 列出驱动、相机和传感器类型；`--json` 输出结构化结果 |
| `selftest --robot FILE` | 检查本地组件；`--command` 会调用保持，并在驱动支持时发送当前关节目标 |
| `mock-gateway` | 返回位姿保持目标的 WebSocket 替身；可重复指定 `--image ROLE[:HxW]` 和 `--sensor NAME:CH1,CH2` |
| `check --robot FILE` | 检查本地组件并完成网关握手 |
| `run --robot FILE --instruction TEXT` | 运行回合循环；支持 `--mode`、`--max-steps`、`--episodes`、`--output` |
| `home --robot FILE` | 按驱动实现回零；会请求运动确认 |
| `detect` | 查看已连接的机械臂和相机候选设备；可选 `--json` |
| `sdk` | 查看厂商 SDK 状态；可选 `--driver` 和 `--install` |
| `login --gateway URL` | 校验已签发的密钥并在本地为该网关保存 |
| `whoami --gateway URL` | 查看当前密钥的信息，如服务报告的机器人绑定和路由权限；可选 `--json` |
| `logout --gateway URL` | 移除本地为该网关保存的密钥 |
| `models --gateway URL` | 查看有权访问的目录，可选 `--model`、`--embodiment` 和 `--all` |
| `init --gateway URL --out FILE` | 根据检测到的硬件生成 YAML；使用前请检查 |
| `scaffold --name NAME` | 生成插件包；可选 `--out`、`--dof`、`--force` |
| `ui` | 打开本地浏览器配置控制台；可选 `--robot`、`--host`、`--port`、`--no-browser` |

`models` 默认列出可用的 `/act` 路由。加 `--all` 查看原生 OpenPI 转发路由。用 `--model ID` 查看输入输出契约。

`init --check-model` 会在路由缺少 `/act`、相机角色不全或模拟驱动无法执行所选动作空间时给出警告。生成配置后用 `robotctl check` 验证完整握手。

`mock-gateway` 默认使用 `127.0.0.1:9000`、模型标签 `mock`、关节位置空间、长度为 10 的动作块和 30 Hz 控制频率。位姿模型用 `--space eef_pose` 或 `--space bimanual_eef_pose`。用 `--horizon` 和 `--hz` 调整动作块长度和控制频率。`front:240x320` 这样的尺寸表示高 240、宽 320。模拟网关提供 WebSocket 交互，不提供 HTTP 目录端点。

## 模式与摘要

`run` 默认运行一个包含 600 个控制节拍的回合；省略 `--mode` 时使用 `safety.start_mode`。`slow` 和 `live` 可能驱动硬件运动。CLI 请求确认运动时请输入 `yes`，只输入 `y` 不会确认；`--yes` 会跳过提示。Python 的 `Robot.run_episode` 没有对应提示。初次检查时请显式使用 `--mode dry_run`。

在 `dry_run` 下，循环会跳过常规的 `driver.command` 调用，但仍可能连接组件，并在故障或数据过期时调用 `driver.hold`。`selftest --command` 可能访问执行器，并会请求确认；默认自检不发送命令。`home` 和 `run --home-first` 会调用驱动的回零功能，让机械臂实际移动。这个过程会绕过常规的安全步长限制。在 `dry_run` 下，CLI 会拒绝 `--home-first`。

`--output episodes.jsonl` 会为每个回合追加一条摘要。`--ask-success` 请求人工判定结果（输入 `y` 表示成功），并将结果报告给网关。执行 `run` 时按 Ctrl+C 会设置本地停止标志，循环到下一个节拍开始时才会检查。按 Ctrl+C 不会中断首次推理的等待，也不能保证机械臂立即保持。真实硬件请一次只运行一个回合：`--episodes` 大于一时，网关停止或安全停止会将运行标记为失败，但同一连接仍可能开始下一回合。欠载、保持、安全限幅原因和 `stopped` 的含义见[控制循环指南](../guides/control-loop.md)。

## 网关凭据

在终端运行 `robotctl login --gateway URL` 时，如果 `--key` 和环境变量都没有提供密钥，命令会提示输入且不回显。登录命令会先通过 `/v1/whoami` 校验密钥，再保存。只有该端点返回 HTTP 404（例如网关版本较旧）时，`--no-verify` 才允许保存密钥。授权失败时仍不能保存。`logout` 只删除本机已保存的密钥，不会撤销已签发的密钥，也不会清除环境变量。

`whoami`、`models` 和 `init` 中的模型检查按顺序使用 `--key`、`--key-env`（默认为 `VLA_MAAS_API_KEY`）和为该网关保存的密钥。读取机器人配置文件的命令遵循 [YAML 密钥查找顺序](robot-file.md)。请优先使用不回显的输入提示或你现有的密钥管理方式，避免将密钥留在命令历史中。托管服务的配置见[访问凭据](../access.md)。

## 打开本地浏览器控制台

```bash
robotctl ui --robot mock.yaml --host 127.0.0.1 --port 8765 --no-browser
```

打开 `robotctl` 打印的完整 URL，保留末尾的 `#token=...`。即使省略访问令牌，页面也能加载，但控制台会拒绝操作。这个令牌只用于本地控制台，与 Baigong API 密钥不同。结束时在终端按 Ctrl+C 关闭控制台。

控制台会显示网关密钥来自哪里。优先使用在页面中输入的密钥，其后依次查找 YAML 中直接填写的密钥、指定的环境变量（默认为 `VLA_MAAS_API_KEY`）、密钥文件和为该网关保存的密钥。在页面中输入的密钥默认只留在内存里。如果选择记住，控制台会把它存入 `robotctl login` 使用的本地凭据文件。
