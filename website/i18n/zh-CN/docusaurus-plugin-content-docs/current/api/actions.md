---
title: "读取动作响应"
description: "绝对目标数组、观测关联、时序和停止响应参考。"
---

发送观测后，服务会回复 `actions`、`stop` 或 `error`。读取 `actions` 字段前，务必先检查 `type`。`PolicyClient` 收到 `error` 时会抛出异常，收到 `stop` 时则直接返回字典。

标准动作响应的结构如下：

```python
{
    "type": "actions",
    "seq": 17,
    "t_obs": 1234.567,
    "space": "joint_pos",
    "mode": "absolute",
    "control_hz": 30.0,
    "server_ms": 84.2,
    "actions": {
        "joint_pos": joint_targets,
        "gripper": gripper_targets,
    },
}
```

上例返回的是关节空间目标。具体有哪些字段，要看路由的 `provides` 契约。`seq` 和 `t_obs` 分别沿用观测的序列号和单调时钟时间戳。`server_ms` 统计网关转换和等待后端回复的总耗时，推理时间也计入其中。它不计机器人与网关之间的传输时间，也不能用来单独衡量模型推理耗时。

## 目标字段

| 字段 | 形状 | 含义 |
| --- | --- | --- |
| `joint_pos` | `[H, dof]` | 绝对关节位置，单位为弧度 |
| `eef_pose` | `[H, 7]` | 在[模型约定的坐标系](../models/compatibility.md) 下，绝对 XYZ（米）后接四元数 x、y、z、w |
| `bimanual_eef_pose` | `[H, 14]` | 每行包含左右臂末端位姿的绝对目标，先左后右 |
| `gripper` | `[H, channels]` | 归一化开度，0 为闭合，1 为张开 |
| `base_pose` | `[H, 3]` | 世界坐标系或里程计坐标系中的绝对 X、Y，单位为米；偏航角使用弧度 |

`H` 是实际返回的行数。传输的数组使用 32 位浮点数。验证和执行时，以实际返回的数组为准；声明的预测时域只是元数据。夹爪默认有一个通道，可通过 `field_dims` 声明通道数。`space` 是机械臂动作空间，为 `joint_pos`、`eef_pose` 或 `bimanual_eef_pose`。契约还可包含额外字段。接收移动底盘动作的机器人必须通过 `action_fields` 声明该能力。

各目标字段中，行号相同的目标对应同一时刻：第 `i` 行对应 `t_obs` 之后 `i / control_hz` 秒。`mode` 始终为 `absolute`，不要再次累加模型增量。执行前检查数组形状、数值是否有限、目标是否过时，以及是否超出本地物理限制。

## 停止处理

停止响应如下：

```python
{"type": "stop", "reason": "..."}
```

这条响应不含动作块。清空待执行的目标，让本地控制器执行机器人的保持操作，然后结束回合。服务只发送一次停止通知，会话仍然打开。如果继续发送观测，服务可能再次返回动作；须在本地明确重启回合后再发送。停止通知只能随观测响应送达，无法充当独立的急停通道，也不能保证硬件立即停止。本地急停仍须独立于服务通信。有关调度和中断的处理方式，见[控制循环指南](../guides/control-loop.md)。
