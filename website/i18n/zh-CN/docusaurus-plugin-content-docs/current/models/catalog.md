---
title: "选择模型"
description: "读取已授权目录，选择正确的模型与机器人形态契约。"
---

选择路由时，先确认输入输出契约和目标任务适合你的机器人应用。光看模型系列名称，无法知道相机该装在哪里、关节如何排序、夹爪如何分配通道，也无法确定机器人要满足哪些训练条件才能按预期工作。

目录只列出你的 API 密钥有权查看的路由。[验证服务访问](../access.md)后，用同一份登录凭据查询：

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

CLI 列表会显示路由 ID 和名称。要查看 `act` 和输入输出契约，请使用下方的详情命令。

## 读取目录条目

目录 API 的每个条目包含 `id`、`display_name` 和 `act` 标志。将 `id` 传给 `PolicyClient` 的 `model` 参数。`act: true` 表示路由提供标准推理接口。该路由当前是否可用、是否适合你的任务，还需另行确认。使用 `PolicyClient` 时请跳过 `act: false` 的路由。

通过 `requires` 和 `provides` 判断接口兼容性。`client_sdk` 可用于了解客户端集成方式。

检查路由的详细要求

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

密钥权限决定能看到哪些路由。公共模型卡的 `support_embodieds` 只记录历史接入机型。其他机型只要满足路由要求，也可使用已授权的路由。最终兼容性以握手为准。

## 检查契约

查看 `requires.images` 中的相机角色和尺寸（`[高, 宽]` 或 `any`），以及 `requires.state` 中的状态字段。动作规格见 `provides`。

契约还可能包含 `requires.sensors`，列出必需的传感器名称和通道。选定的网关和路由都要支持自定义相机角色和传感器，才能使用这些输入。仅更新客户端不会让托管模型接受这些输入。请参阅[传感器输入](../guides/sensors.md)。

详情响应可能包含模型卡，里面有模型说明和客户端集成提示。记下路由 ID 和契约修订版本，方便复现这次集成。目录里的预测时域是元数据，可能只是暂定值。会话契约以 `server_hello` 为准，行数以实际返回的数组为准。

### 示例：选择 GPT-6.3 配置

两种配置都支持 `size: any`，各视角可用不同分辨率，每张图像最多 1,166,400 像素。控制频率均为 5 Hz，每次返回一步动作。请使用当前组织授权的路由 ID。

| 路由示例 | 相机角色 | 上报状态与执行动作 |
| --- | --- | --- |
| `gpt63_single_arm` | `front`、`wrist` | 7 维 `eef_pose` 和 1 维夹爪 |
| `gpt63_dual_arm` | `front`、`wrist_left`、`wrist_right` | 14 维 `bimanual_eef_pose` 和 2 维夹爪，左臂在前 |

两种配置均用 `io.pose_frame: same_as_input`。每个目标位姿沿用对应观测的坐标系。控制器需要能执行末端位姿目标。若驱动仅接受关节位置，请先在设备侧实现并验证逆运动学。调用前按[兼容性检查](compatibility.md)核对设备。
