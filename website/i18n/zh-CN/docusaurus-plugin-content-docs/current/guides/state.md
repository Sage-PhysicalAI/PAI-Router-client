---
title: "准备机器人状态"
description: "使用实测状态、SI 单位、归一化夹爪值和明确的坐标系。"
---

用当前实测值构建状态。跟踪误差、抓住物体或关节受阻都可能让实际位姿偏离上次下发的目标，因此不能用目标值代替实测值。发送会话 `requires.state` 列出的所有字段。

当前客户端支持单独发送[传感器读数](sensors.md)。把力、力矩和自定义通道放在 `obs.sensors` 中。`state` 的字段固定，见下表。

| 字段 | 宽度 | 约定 |
| --- | --- | --- |
| `joint_pos` | `dof` | 关节位置，单位为弧度 |
| `joint_vel` | `dof` | 关节速度，单位为弧度每秒 |
| `eef_pose` | 7 | 在[模型约定的坐标系](../models/compatibility.md) 下，XYZ（米）后接四元数 x、y、z、w |
| `bimanual_eef_pose` | 14 | 左右各 7 维，格式同上，先左后右 |
| `gripper` | 默认为 1 | 每个通道的归一化开合程度：0 为闭合，1 为张开 |
| `base_pose` | 3 | X、Y，单位为米，偏航角，单位为弧度；世界或里程计坐标系 |

协议用归一化开度表示夹爪状态，不用以米为单位的宽度。如果用 `PolicyClient` 构建观测，应用需要自行把设备读数映射到 `[0, 1]`。`RobotDriver` 则应在 `RobotState.gripper` 中返回符合 `RobotSpec.gripper_range` 的原始设备值，由 `RobotAdapter` 执行归一化，避免重复转换。多通道夹爪驱动应设置 `RobotSpec.gripper_channels`，并按约定的通道顺序返回一维数组。适配器会在 `RobotHello.field_dims["gripper"]` 中声明宽度；直接使用 `PolicyClient` 的应用需要自行声明。

## 发送前验证

把测量值放入长度符合预期的一维数组，并检查每个数值是否有限。下面以六个关节、一个夹爪为例：

```python
import numpy as np

joint_pos = np.asarray(measured_joint_rad, dtype=np.float32)
gripper = np.asarray([measured_open_fraction], dtype=np.float32)
assert joint_pos.shape == (6,)
assert np.isfinite(joint_pos).all()
assert gripper.shape == (1,) and 0 <= gripper[0] <= 1
```

测量值来自驱动。换用其他机器人时，按它声明的 `dof` 和通道布局检查。

检查 `eef_pose` 的四元数顺序：单位旋转为 `[0, 0, 0, 1]`。如果驱动返回欧拉角或轴角，先转换再填入协议字段。确认驱动报告的是法兰位姿还是工具中心点位姿。模型契约和控制器必须采用同一个参考点。

协议中的关节位置是以弧度为单位的绝对位置。如果设备提供角度值（度）、编码器计数或归一化数值，请先转换再构建观测。服务会将标准测量值映射为模型的内部表示，并返回绝对动作目标。进入[控制循环](control-loop.md)前，请先验证一条录制样本及其预测目标。
