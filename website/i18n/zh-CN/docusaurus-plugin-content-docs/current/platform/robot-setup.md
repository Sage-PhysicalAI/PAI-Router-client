---
title: "机器人接入"
description: "从识别硬件、安装驱动到第一次 slow 和 live 运行的完整接入流程。"
---

在机器人 PC 上配置机械臂、相机和 Baigong 客户端。先按[快速开始](getting-started.md)安装并核对身份，在同一 Bash 终端继续。自定义机型的插件接口见[开发机器人](../guides/plugins.md)。

## 1. 识别硬件

```bash
robotctl detect
robotctl sdk
```

`detect` 从 `/dev` 和 `/sys` 枚举设备。`sdk` 显示厂商 SDK 和依赖状态。用 `selftest` 检查实际读数和限位，再用 `check` 验证驱动连接和网关握手。

## 2. 安装对应驱动

以下为配置示例。先用[机型目录](api.md)的精确 ID 核对驱动、适用 SDK 版本和模板。模型详情的 `client_sdk` 可指向另一套客户端。

| 机型 | 安装和核对 |
| --- | --- |
| Piper · `piper` | `make install EXTRAS=piper,realsense,uvc,jpeg`，准备 CAN 接口。 |
| ARX X5 · `arx` | 在新环境使用 `make install PY_VERSION=3.11 EXTRAS=realsense,jpeg`，按[真实机械臂指南](../guides/real-arm.md)准备 realarm、ROS 和双 CAN。双臂 Lift-2 的机型 ID 为 `arx_lift2`，按其路由的 SDK 说明接入。 |
| 模拟机械臂 · `mock` | `make install EXTRAS=jpeg`，本机演练见[无硬件测试](../guides/testing.md)。 |
| FR3 · `fr3` | 在机型卡核对 `sdk.driver`（roboapi）、最低 SDK 版本、系统依赖与模板路径。若交付仓库的版本低于机型卡要求，请服务方确认可用版本。 |

补装 Python 依赖时，使用运行 `robotctl` 的解释器。例如在已激活的 uv 环境中，使用 `uv pip install --python "$VIRTUAL_ENV/bin/python"` 加上机型要求的软件包名。

## 3. 选择模型路由

以下以 Piper 为例。先查当前 Key 可用的路由，再核对所选路由的输入和动作要求。

```bash
robotctl whoami --gateway "$MAAS_GATEWAY" --json
robotctl models --gateway "$MAAS_GATEWAY"
```

有匹配路由时，分别输入列表中的路由 ID 和 Key 绑定的机器人 ID。未绑定时为设备选用独立 ID。若匹配多条路由，向服务方确认任务、checkpoint 和动作契约。

```bash
read -r -p 'Piper 路由 ID：' MAAS_MODEL
```

```bash
read -r -p '机器人 ID：' MAAS_ROBOT_ID
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

## 4. 生成 robot YAML

**自定义机型**可从机型卡查看接口匹配的模型，复制选中配置的调用 ID。下载设备模板，把 `gateway.model` 中的 `YOUR_MODEL_ROUTE_ID` 替换为这个 ID。`robotctl init --driver` 只列出内置 SDK。使用自定义驱动时，先安装插件，在模板中设置 `driver.kind` 并补齐设备参数。核对驱动声明的 `RobotSpec.embodiment` 与机型 ID 一致，再按第 5 步验证。

以下命令用于内置 Piper 驱动。

```bash
ROBOT_YAML="robots/$MAAS_ROBOT_ID.yaml"
robotctl init \
  --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" \
  --robot-id "$MAAS_ROBOT_ID" --driver piper --out "$ROBOT_YAML" \
  --check-model
```

以下为配置节选。地址、路由、ID 和设备路径取本机实际值，工作空间和夹爪范围按设备标定填写。

```yaml
robot_id: piper-01

gateway:
  url: wss://pai-router.shlab.org.cn/gateway
  model: pi05_piper
  api_key_env: VLA_MAAS_API_KEY

driver:
  kind: piper

cameras:
  front: {kind: realsense, serial: "..."}
  wrist: {kind: uvc, device: /dev/video2}

safety:
  start_mode: dry_run
  workspace: {x: [0.05, 0.6], y: [-0.4, 0.4], z: [0.02, 0.5]}
```

SDK 的本机示例使用六轴模拟驱动和两路测试相机，配套本机网关返回关节目标。以下字段来自客户端仓库的 `packages/vla-maas-robot/robots/mock.yaml`。

```yaml
driver: {kind: mock, dof: 6}
cameras:
  front: {kind: mock, width: 320, height: 240, fps: 30}
  wrist: {kind: mock, width: 320, height: 240, fps: 30, seed: 1}
```

接自己的设备时，模型详情的 `requires.images` 给出角色及目标尺寸。例如模型要求 `wrist` 时，将它绑定到手腕处的相机序列号、设备路径或仿真取图接口。真机未检测到相机时，请手动补齐相机配置。只有模拟驱动会自动使用模拟相机。重名或额外的相机可能被标记为 `extra_1`、`extra_2` 等，请核对实际视角后分配角色。在本机预览中逐路遮挡或改变视野，核对来源、朝向和颜色。同尺寸的相机互换后仍可能通过握手。

## 5. 自检

```bash
robotctl selftest --robot "$ROBOT_YAML"
robotctl check --robot "$ROBOT_YAML"
```

前者读取设备、相机和传感器。后者再核对网关握手和模型卡。401 时先查身份，403 时按正文核对租户、绑定 ID 与模型权限，4400 时按不匹配项修正配置。[故障排查](troubleshooting.md)

## 6. 先 dry_run

按模型支持的任务输入指令，在当前终端保留该变量供后续运行使用。

```bash
read -r -p '任务指令：' MAAS_TASK
```

```bash
robotctl run --robot "$ROBOT_YAML" --instruction "$MAAS_TASK" --mode dry_run --max-steps 60
```

`inferences` 是收到的动作块数，`commands_sent` 在此模式下为 0。通过 `safety.clamped` 检查限幅次数。核验关节方向、夹爪刻度和坐标系时，对照已知姿态下的动作首行与设备读数。[API 参考](api.md) · [延迟与断供排查](troubleshooting.md)

## 7. slow 与 live

确认 checkpoint 适用于当前机型和任务，清空工作区，并将硬件急停置于操作员手边。归位会移动机械臂，先核实该机型的 home 姿态。下面的命令在同一进程归位一次，再进行有界的 `slow` 运行。若已按设备指南用 `robotctl home` 单独归位，启动时省略 `--home-first`；ARX X5 使用同进程归位。

```bash
robotctl run --robot "$ROBOT_YAML" --instruction "$MAAS_TASK" --mode slow --home-first --max-steps 60
```

确认实际运动方向、夹爪和时序符合任务要求后，可将模式改为 `--mode live`。软件安全层不能替代硬件急停。

## 多台机器人

每台机器人使用独立 Key，绑定自己的 `robot_id`，便于单独撤销访问和统计用量。在 `gateway.api_key_env` 中填写保存 Key 的环境变量名。
