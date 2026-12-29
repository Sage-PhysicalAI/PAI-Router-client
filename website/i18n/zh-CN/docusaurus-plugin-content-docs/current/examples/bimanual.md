---
title: "描述双臂机器人"
description: "显式声明关节顺序、夹爪通道宽度和可选的移动底盘动作。"
---

双臂观测使用标准协议字段。每个字段的宽度和顺序以具体模型契约为准。

如果应用自行实现控制器，可以参考本例组织协议字段。只要驱动声明 `RobotSpec.gripper_channels`，并能读取和接收相应宽度的数组，高层 [Robot 封装](../sdk/robot.md)就能处理多个夹爪通道。内置的 `quanta_x1_pro` 驱动就是一例。高层封装只提供一个末端执行器位姿，无法读取移动底盘状态或发送底盘命令。如果契约涉及移动底盘，应用须自行实现完整的字段布局。

本例有两条六关节机械臂，每条臂有一个夹爪通道。`joint_pos[12]` 中先放左臂关节，再放右臂关节；`gripper[2]` 也按先左后右排列。实际使用时，请核对分配给你的路由是否采用这些约定。

## 声明宽度和能力

```python
from vla_maas_protocol import RobotHello

hello = RobotHello(
    robot_id="YOUR_ASSIGNED_ROBOT_ID",
    embodiment="YOUR_ASSIGNED_BIMANUAL_EMBODIMENT",
    dof=12,
    images=["front", "wrist_left", "wrist_right"],
    state=["joint_pos", "gripper"],
    action_spaces=["joint_pos"],
    field_dims={"gripper": 2},
    action_fields=["gripper"],
)
```

上面的相机角色仅供参考。实际使用的角色和图像尺寸以网关针对该模型和机器人形态返回的值为准。将 `field_dims["gripper"]` 设置为通道总数。如果两个夹爪各有两个独立通道，宽度应填 4，而非 2。只有 `gripper` 可以指定宽度。`eef_pose` 固定为七个值，不能通过 `field_dims` 扩展成两个位姿。

如果网关返回的契约要求额外的相机，可以使用[自定义角色](../guides/cameras.md)。其他测量值通过[具名传感器输入](../guides/sensors.md)发送，不会增加状态或动作字段。

## 构建实测状态

```python
import numpy as np

state = {
    "joint_pos": np.concatenate([left_joint_rad, right_joint_rad]).astype(np.float32),
    "gripper": np.asarray([left_open_fraction, right_open_fraction], dtype=np.float32),
}
```

用驱动读到的实测状态填写这些变量。先分别检查两条机械臂的关节顺序和正负方向，再检查双臂的预测结果。按本例契约，返回的 `joint_pos` 形状是 `[H,12]`，`gripper` 形状是 `[H,2]`。拆分两条臂的目标时，沿用约定的顺序和控制时序。

## 仅在支持时添加移动底盘

`action_fields` 列出额外动作能力，与机械臂的 `action_spaces` 分开。如果契约返回 `base_pose`，就要在 `action_fields` 中加入 `"base_pose"`。本例有两个夹爪，列表因此为 `["gripper", "base_pose"]`。如果契约要求提供实测 `base_pose[3]`，请填写世界或里程计坐标系下的 X、Y（米）和偏航角（弧度）。返回的底盘目标为绝对值。

只有控制器能执行底盘目标时，才声明移动底盘能力。夹爪的左右顺序也要单独确认，宽度并不能说明顺序。执行任何双臂或移动底盘动作前，先检查用录制数据得到的响应，并按[控制循环指南](../guides/control-loop.md)处理。
