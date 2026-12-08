---
title: "回放已录制的观测"
description: "使用完整 Python 示例准备固定契约，并检查真实推理响应。"
---

集成硬件控制器之前，可以先用录制的数据检查 API。[下载示例脚本](pathname:///examples/recorded_observation.py)可准备一条观测。如果选择向有权访问的路由发送观测，脚本会打印返回的目标。脚本不调用执行器或驱动。

## 示例契约与数据

脚本使用固定契约：形态为 `piper`，输入包含六个关节坐标、一个夹爪通道和 224×224 的 RGB 图像（`front` 和 `wrist`），输出为绝对值形式的 `joint_pos` 和 `gripper`。使用前须确认分配给你的路由符合这份契约。示例不指向任何公开可用的模型。

将录制的数据保存到 `.npz` 文件中，包含以下数组：

| 数组键 | 形状和类型 | 含义 |
| --- | --- | --- |
| `front` | `uint8[224,224,3]` | 准备好的前置 RGB 帧 |
| `wrist` | `uint8[224,224,3]` | 准备好的腕部 RGB 帧 |
| `joint_pos` | 数值 `[6]` | 实测关节角，单位为弧度 |
| `gripper` | 数值 `[1]` | 实测归一化开合程度，范围为 `[0,1]` |

脚本以 `allow_pickle=False` 读取文件，核对数组形状，确认状态值都是有限数，再将状态转成 `float32`。录制数据和标定相机需另行完成。用采集应用同步取得的实测值填写下例中的变量。

```python
import numpy as np

# Replace these variables with values from the same capture.
np.savez(
    "observation.npz",
    front=front_rgb,
    wrist=wrist_rgb,
    joint_pos=joint_rad,
    gripper=opening,
)
```

## 不调用推理，仅准备数据

```bash
python recorded_observation.py --observation observation.npz   --instruction 'pick up the red cube'
```

脚本打印处理后的数组形状，然后退出。这一步只检查本地数据，不会连接 Baigong，也不会收到模型响应。

## 发送一次真实请求

按[服务访问](../access.md)一节设置 `MAAS_GATEWAY`、`MAAS_MODEL` 和 `MAAS_ROBOT_ID`，并验证密钥。脚本使用已保存的登录凭据，或者你显式设置的 `VLA_MAAS_API_KEY`。确认路由符合契约且密钥有权访问后，在命令末尾加上 `--send`。脚本会检查会话契约，打印动作数组的形状及第一行目标，处理 `stop`，并始终关闭会话。

如果会话要求传感器读数，脚本会退出，不会发送缺少读数的观测。如果已经有服务访问权限，但手头没有录制数据，可下载 [Baigong 101](../tutorials/maas-101.md) 的样例，在有权访问且契约匹配的路由上试用。

发送观测时，脚本会取一个新的单调时钟时间戳，用作本地回放的时间基准。它不代表原始采集时刻。切勿在真实机器人上执行返回的目标。它们对应的是录制时的场景，现场已经发生变化。先用这些目标检查约定和响应结构，再继续[机器人集成](../guides/robot-integration.md)。
