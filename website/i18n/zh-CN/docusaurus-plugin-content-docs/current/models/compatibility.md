---
title: "检查兼容性"
description: "推理前匹配相机、传感器通道、状态字段、动作能力和机器人语义。"
---

握手成功表示声明的能力符合模型契约。仍需在集成时核实：声明的各项尺寸是否与实际机器人一致，实测值是否符合模型契约中的物理约定。

## 检查声明的接口

选定模型和机器人形态后，逐项核对机器人是否能满足要求：

| 模型声明 | 机器人必须提供 |
| --- | --- |
| `requires.images` | 列出的每个相机角色 |
| `requires.state` | 列出的每个状态字段，且宽度正确 |
| `requires.sensors`（如有） | 列出的每个传感器及通道，并声明读数形状 |
| `provides.space` | `action_spaces` 中受支持的条目 |
| 额外动作字段 | 执行所声明字段的能力 |

如果有形态卡，可以查到 `dof`、支持的动作空间、状态字段、`field_dims` 和 `action_fields`，也可能查到相机角色和传感器布局。即便形态相同，各台机器人的相机和传感器也可能不同，声明时应以这台机器人实际安装的设备为准。查询模型详情时指定要用的 `embodiment`，在连接前选定对应的形态要求。

以单臂机器人为例：

```python
from vla_maas_protocol import RobotHello

hello = RobotHello(
    robot_id="YOUR_ASSIGNED_ROBOT_ID",
    embodiment="piper",
    dof=6,
    images=["front", "wrist"],
    state=["joint_pos", "gripper"],
    action_spaces=["joint_pos"],
)
```

只有实际硬件和分配给你的契约都与上例一致，才能使用这份声明。只声明机器人确实具备的相机和动作能力。

自定义相机角色和传感器名称必须匹配 `^[a-z][a-z0-9_]{0,31}$`。传感器声明描述可用形状，例如 `sensors={"wrist_ft": {"force": [3]}}`；模型通过 `requires.sensors={"wrist_ft": ["force"]}` 请求通道。请使用[协议辅助函数](../sdk/messages.md)根据声明的形状检查每条观测。传感器提供模型输入，不会引入额外动作空间或任意状态字段。

路由支持哪些输入，以分配给你的网关返回的契约为准。升级 SDK 后，仍可使用原先不需要传感器的契约。如果路由需要传感器，客户端和网关都必须支持这些输入。请参阅[会话协商](../api/session.md)和[传感器指南](../guides/sensors.md)。

## 检查物理含义

请验证关节顺序和正负方向、相机视角和预处理、任务指令措辞、夹爪归一化，以及末端执行器坐标系约定。传感器的单位、轴、标定、通道顺序和采样时序都要按分配给你的模型契约核对。`eef_pose` 使用机器人基座坐标系和 `xyzw` 四元数。移动底盘使用世界或里程计坐标系。控制器必须按照服务的约定解释绝对目标。

多个夹爪通道需要显式设置 `field_dims`；移动底盘目标需要在 `action_fields` 中显式包含 `base_pose`。请参阅[双臂示例](../examples/bimanual.md)。

收到 `server_hello` 后，如果能力或身份不匹配，可在 `ProtocolError.problems` 中查看不匹配项。服务会以代码 `4400` 关闭连接。请修正声明或选择正确的路由。握手前的 HTTP 拒绝和其他关闭情况见[错误与关闭代码](../api/errors.md)。如果握手成功但返回的目标看起来不对，先只用录制数据检查响应，按[故障排查](../troubleshooting.md)核对各项约定。
