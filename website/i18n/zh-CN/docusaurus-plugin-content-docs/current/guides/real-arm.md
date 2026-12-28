---
title: "调试真实机械臂"
description: "从本地组件检查逐步推进到明确获准且契约兼容的策略运行。"
---

先完成[本地模拟和组件检查](testing.md)，再阅读[机器人集成指南](robot-integration.md)。只要使用真实驱动，检查就可能在连接、启动或清理时访问已通电的设备。`dry_run` 和保持姿态的 mock 都不能证明硬件安全。

机械臂开始运动之前，操作员必须批准该机械臂使用的检查点、任务、物理约定、起始姿态和限值。请清空工作空间，验证本地保持和关闭行为，并确保硬件急停随时可用。即使认得模型名称或关节数量相同，也要核实兼容性。

## 1. 准备访问权限和机器人 PC

按[安装指南](../installation.md)选择适用于当前硬件的客户端版本。按需选择 Piper 和相机可选依赖；ARX X5 使用 CPython 3.11 及单独安装的厂商软件栈。机器人 PC 无需安装模型引擎。

按[服务接入](../access.md)查找路由 ID，并确认密钥可使用的机器人 ID。请与集成联系人确认实际设备对应的机器人形态、确切检查点和获准任务。即使目录里有这个模型，或握手已经成功，也需要逐项确认。设置已确认的值：

```bash
export MAAS_GATEWAY='https://YOUR_SUPPLIED_SERVICE_HOST'
export MAAS_MODEL='YOUR_ASSIGNED_MODEL_ID'
export MAAS_ROBOT_ID='YOUR_ASSIGNED_ROBOT_ID'
```

通过常用的密钥管理方式提供 `VLA_MAAS_API_KEY`。将占位值替换为实际分配的服务信息。不要将密钥写入共享机器人文件或版本控制。

## 2. 检查硬件和厂商要求

```bash
robotctl detect
robotctl sdk --driver piper
```

ARX 请改用 `robotctl sdk --driver arx`。检测结果只列出候选设备，实际使用的 CAN 接口、相机设备和序列号还需要核对。Piper 对已确认的 CAN 端口使用厂商 SDK 的 `can_activate.sh` 流程，通常速率为 1 Mbps。ARX 使用设备对应的 slcan 配置、`bimanual_path`、已加载的 ROS 2 环境和厂商库路径。沿用操作员已经验证可用的启动方式，不要猜测路径。

## 3. 生成并检查机器人配置文件

以下命令选择 Piper；配置 ARX X5 时，请在相应命令中使用 `--embodiment arx` 和 `--driver arx`：

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" --embodiment piper
robotctl init --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" \
  --robot-id "$MAAS_ROBOT_ID" --driver piper --out robot.yaml --check-model
```

`init` 生成初始配置。`--check-model` 会警告缺少相机角色或目录出错。它不会应用契约，命令也不会因这些警告失败。真机未检测到相机时，请在 YAML 中手动配置。仅仿真测试使用 `--mock-cameras`。运行机械臂前，请逐一确认每个必需角色对应的真实设备。请检查相机视角和预处理、夹爪范围、关节顺序、受支持模式、模型频率、实测工作空间，以及操作员批准的回零目标。Piper 和 ARX 的示例使用 `home_joints`。确认 `safety.start_mode: dry_run`。ARX 还需用已确认的值替换关节限位占位值。请参阅[机器人配置文件参考](../sdk/robot-file.md)。

## 4. 运动前检查组件和推理

```bash
robotctl selftest --robot robot.yaml
robotctl check --robot robot.yaml
```

selftest 默认跳过 command 和 hold 测试。用 `--command` 启用这些测试前，需要另行准备。`check` 会打开组件并完成网关握手。两条命令都不会显示实际图像或预测值。请核对报告的检查点和修订版本是否与操作员批准的契约一致。

用检查过的配置采集一条观测并查看预测目标，需要先安装 Pillow，再运行下面的 Python 示例。它会打开配置中的设备，并向分配的路由发送一条观测；运行前，先取得访问设备和发送这条观测的许可。示例会把预处理和编码后的图像保存到本地，不会发送策略动作命令。

```python
from uuid import uuid4

import numpy as np
from PIL import Image
from vla_maas_protocol import decode_image
from vla_maas_robot import Robot

with Robot.from_config("robot.yaml") as robot:
    robot.connect()
    sample = robot.snapshot()
    obs = robot.adapter.build_obs(
        sample["state"], sample["images"], sensors=sample["sensors"],
        seq=1, episode_id=str(uuid4()), instruction="YOUR_OPERATOR_APPROVED_TASK",
        jpeg_quality=robot.control.jpeg_quality,
    )
    for role, image in obs["images"].items():
        Image.fromarray(decode_image(image)).save(f"review-{role}.png")
    print("Measured state:", obs["state"])
    reply = robot.client.request(obs)
    print("Session:", robot.client.session_id, "revision:", robot.client.ready.get("revision"))
    if reply.get("type") != "actions":
        raise SystemExit(f"No action chunk: {reply}")
    np.savez("review-actions.npz", **reply["actions"])
    print({field: values.shape for field, values in reply["actions"].items()})
```

请将示例和下方命令中的任务占位值换成获准指令。结合实测状态检查保存的图像和预测目标，切勿执行这条观测返回的目标。检查完后，用 `dry_run` 跑一个短回合，验证时序和 SDK 的过滤行为：

```bash
robotctl run --robot robot.yaml --instruction 'YOUR_OPERATOR_APPROVED_TASK' --max-steps 100 --mode dry_run
```

这个回合仍可能调用 hold。如果出现下列情况，先查明原因再继续：

| 信号 | 下一步检查 |
| --- | --- |
| 身份验证或权限错误 | 已签发密钥、机器人 ID 和路由权限 |
| 未知路由或推理不可用 | 分配的路由和运营方配置 |
| `4400` / 不兼容 | 必需相机、状态、传感器和动作空间 |
| `4409` | 与现有机器人会话的负责人协调 |
| 目标供应不足、保持或控制时刻延迟 | 网络时序、相机数据年龄和阻塞式驱动调用 |
| 连续截断或安全停止 | 单位、限值、标定、初始姿态和策略约定 |

## 5. 执行经操作员批准的运行检查

只有完成上述检查并获得操作员明确批准后，才能开始短时间慢速运行：

```bash
robotctl run --robot robot.yaml --instruction 'YOUR_OPERATOR_APPROVED_TASK' --max-steps 100 --mode slow
```

请保留 CLI 确认提示。只有在使用同一兼容契约的慢速运行经过检查后，才考虑 `live`：

```bash
robotctl run --robot robot.yaml --instruction 'YOUR_OPERATOR_APPROVED_TASK' --max-steps 100 --mode live --ask-success --output episodes.jsonl
```

回零是单独的运动：`robotctl home --robot robot.yaml` 使用配置的回零目标，并绕过循环中常规的单步限值。Piper 停放时，关节可能就在限位边界。由操作员选择合适的准备姿态，示例里的零姿态不一定合适。

RoboAPI 回零要配置由操作员批准的笛卡尔位姿 `home_pose`，而不是关节位置 `home_joints`。驱动会连续发送目标，并用实测位姿确认机械臂是否到位。准备配置文件时，请核对 [RoboAPI 回零参数](../sdk/robot-file.md#roboapi)。

如果 ARX 厂商软件栈在命令进程退出时释放力矩，单独的回零进程可能无法保持姿态。获得批准后，可以用 `run --mode slow --home-first` 在同一个进程里完成回零和回合运行。回零使用厂商流程，并在连接网关前开始；控制循环的单步限值和网关拒绝连接都不能阻止这段运动。请在实际设备上验证该流程。

出现任何意外运动时，请使用经过验证的本地流程停止。服务停止、清理和驱动 hold 调用都不能保证电机力矩。再次尝试前，保存机器人配置、客户端修订版本、会话标识和回合摘要，以便排查。
