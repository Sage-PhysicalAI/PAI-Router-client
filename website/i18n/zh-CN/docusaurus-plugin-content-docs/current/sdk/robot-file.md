---
title: "机器人配置文件"
description: "通过 YAML 配置客户端组件、标定、控制时序和安全限制。"
---

[`Robot.from_config(path)`](robot.md) 和 [`robotctl`](robotctl.md) 读取同一份机器人配置。在这份 YAML 文件中指定本地组件和网关路由。模型检查点路径和后端部署需要另行配置。

## 完整模拟配置

将以下内容保存为 `mock.yaml`。它不使用硬件库，连接本地模拟网关时无需 API 密钥。

```yaml
robot_id: mock-01
gateway:
  url: ws://127.0.0.1:9000
  model: mock
driver:
  kind: mock
  dof: 6
cameras:
  front:
    kind: mock
    width: 224
    height: 224
    fps: 30
sensors:
  wrist_ft:
    kind: mock
    channels: {force: [3], torque: [3]}
    rate_hz: 100
calibration:
  gripper: {raw_range: [0.0, 0.08], invert: false}
control:
  prefetch_threshold: 5
safety:
  start_mode: dry_run
```

`robot_id` 和 `driver` 为必填项。网关、相机、传感器、标定、控制和安全设置都有默认值。运行 `selftest` 不需要网关；运行 `check` 和 `run` 则要填网关 URL 和模型。加载器会拒绝未知的顶层键，也会拒绝 `control`、`safety` 和 `calibration` 下一层的未知键。`calibration.gripper` 或 `calibration.base_frame` 内多写了键则不会报错。测试前请检查标定字段的拼写。

## 网关与组件类型

| 网关键 | 默认值 | 含义 |
| --- | --- | --- |
| `url` | 空 | 服务源地址；托管服务通常使用 HTTPS/WSS |
| `model` | 空 | 分配的路由 ID |
| `api_key` | 无 | 显式密钥；建议使用环境变量引用 |
| `api_key_env` | 无 | 存储密钥的环境变量名称 |
| `api_key_file` | 无 | 存储密钥的私有文件；相对路径以 YAML 所在目录为准 |
| `request_timeout_s` | 按路由 | 客户端默认等待每条握手响应 5 秒。握手成功后，客户端使用当前模型的 `ready.inference_timeout_s`。字段缺失或无效时回退到 5 秒。显式设置的 `request_timeout_s` 在所有模型和握手过程中均优先。 |

YAML 加载器按以下顺序查找：非空的 `api_key`、`api_key_env` 指定的环境变量、`api_key_file`，最后是 [`robotctl login`](robotctl.md) 为 `gateway.url` 保存的密钥。没写 `api_key_env`，或者指定的环境变量未设置时，加载器会继续查找后续来源。它不会自动读取 `VLA_MAAS_API_KEY`。如果希望读取机器人配置的命令使用这个变量，请设置 `api_key_env: VLA_MAAS_API_KEY`。加载器未找到密钥时，`Robot.from_config` 仍可通过 Python 构造函数读取 `VLA_MAAS_API_KEY`。如果用密钥文件，请把密钥放在第一个非空行，并确保当前用户能读取。在 POSIX 上，文件不得给所属组或其他用户任何权限，例如可设为 `600`。文件不可读、为空或权限过宽时，加载器会报错。请勿将已签发的密钥存入共享 YAML 文件。

`driver.kind`、`cameras.<role>.kind` 和 `sensors.<name>.kind` 选择内置或已安装的[插件](../guides/plugins.md)。组件专用键作为参数传给构造函数，相机的 `crop` 由 SDK 处理。内置驱动为 `mock`、`piper`、`arx`、`quanta_x1_pro` 和 `quanta_x1_pro_mock`。内置相机为 `mock`、`uvc`、`realsense` 和 `quanta`；内置传感器为 `mock`。新版客户端还提供下文介绍的 `roboapi` 驱动和相机类型。可选依赖见[安装指南](../installation.md)。

相机角色和传感器名称遵循[协议词汇](messages.md)。设置 `crop: [height, width]` 后，客户端会先从相机图像中央裁剪，再缩放到模型要求的尺寸。适配器仅发送所需的相机角色和传感器通道。详见[相机](../guides/cameras.md)和[传感器](../guides/sensors.md)。

客户端源码提供两个 Quanta X1 Pro 示例：`packages/vla-maas-robot/robots/quanta_x1_pro.yaml` 用于厂商硬件，`quanta_x1_pro_mock.yaml` 用于进程内模拟。两者均使用 12 个关节、两个夹爪通道，均先左后右，动作空间为关节位置。真实硬件的驱动默认设为 `motion_enabled: false`，需要在机器人主机运行厂商 SDK 和 ROS 2 容器。`quanta` 相机可以选用 `head`、`left_wrist` 或 `right_wrist` 视频流。模拟配置使用合成图像，不需要厂商容器。如果保留示例中的 JPEG 设置，仍需安装 Pillow。使用前请根据自己的访问权限和模型契约核对示例中的路由和网关。

## 用模拟驱动核对自定义机型

在上面的配置中替换 `driver`，按机型卡填写动作空间、可上报状态和附加动作。

```yaml
driver:
  kind: mock
  embodiment: lab_dual
  dof: 12
  modes: [bimanual_eef_pose]
  state: [bimanual_eef_pose, gripper]
  action_fields: [gripper]
  gripper_channels: 2
```

`state` 支持 `joint_pos`、`joint_vel`（模拟值为零）、`eef_pose`、`bimanual_eef_pose` 和 `gripper`。上报夹爪状态与执行夹爪动作独立设置。只读夹爪可保留 `state` 中的 `gripper`，并设置 `action_fields: []`。模拟驱动不支持移动底盘，位姿动作仅用于 `dry_run`。

## RoboAPI {#roboapi}

按[安装指南](../installation.md#2-安装同一版本的两个包)选择支持 RoboAPI 的客户端版本。将 `driver.kind` 设为 `roboapi`，并安装机械臂、夹爪和相机所需的 RoboAPI 适配器。客户端仓库中的 FR3 模板 `packages/vla-maas-robot/robots/fr3.yaml` 在注释中说明了各项现场参数的填写方法。使用前要核对自己设备的机器人 ID、路由、设备参数和标定。该驱动接收 `eef_pose` 动作目标。

| 驱动字段 | 默认值 | 含义 |
| --- | --- | --- |
| `home_pose` | 未设置 | 回零必填。使用机械臂基座坐标系中的法兰原生位姿，格式为 `[x, y, z, qx, qy, qz, qw]`，位置单位为米。 |
| `home_speed_m` | `0.01` | 回零的平移速度，单位为米每秒。 |
| `home_rot_speed` | `0.15` | 回零的旋转速度，单位为弧度每秒。 |
| `home_gripper` | 未设置 | 可选。机械臂到位后设定的归一化夹爪开度。 |

驱动会连续发送一系列目标，让机械臂逐步接近设定的位姿。默认最多等待 120 秒，实测位姿的位置误差和姿态误差须分别在 5 毫米和 3° 以内。超时后请先检查设备，再决定是否重试。回零前请按[真实机械臂接入指南](../guides/real-arm.md)完成检查并取得操作员批准。

## 标定

`calibration.gripper.raw_range` 指定夹爪闭合和张开时的数值，使用驱动的单位。未指定时使用驱动声明的范围。`invert` 默认为 false。适配器会在驱动数值和协议采用的归一化开度之间转换。驱动有多个夹爪通道时，每个通道共用这组范围和反转设置。

`calibration.base_frame.xyz` 和 `.rpy` 都有三个分量，默认全为零。前者表示机械臂基座在标准坐标系中的位置，单位为米；后者按横滚、俯仰、偏航的顺序表示姿态，单位为弧度。适配器对单臂 `eef_pose` 观测应用该变换，对目标应用逆变换。双臂 `bimanual_eef_pose` 由驱动分别处理左右臂的坐标转换。请使用实测标定值和正确的物理工具参考点。

## 控制默认值

| 键 | 默认值 | 作用 |
| --- | --- | --- |
| `control_hz` | 模型频率 | 每秒控制节拍数 |
| `execute_steps` | 所有行 | 每个动作块最多保留的行数 |
| `prefetch_threshold` | `10` | 剩余行数达到此值时请求下一个动作块 |
| `in_flight` | `1` | 请求并发数；标准客户端将其限制为一 |
| `blend` / `blend_steps` | `none` / `5` | 可选的 `linear` 过渡混合 |
| `smoothing` | `1.0` | 新目标在 `(0, 1]` 中的权重；一表示关闭平滑 |
| `jpeg_quality` | 无 | 用指定质量的 JPEG 替代原始图像传输；需要 Pillow |
| `max_frame_skew_ms` | `50.0` | 相机帧的采集时间早于状态采集时间，且相差超过此值（毫秒）时发出警告 |

除非集成已验证其他时序约定，否则请保持模型的控制频率。预取和平滑会改变执行行为，详见[控制循环](../guides/control-loop.md)。

## 安全默认值

| 键 | 默认值 | 作用 |
| --- | --- | --- |
| `start_mode` | `dry_run` | 未显式覆盖时使用的初始模式 |
| `slow_scale` | `0.2` | 慢速模式下的步长限制缩放比例 |
| `joint_margin_rad` | `0.05` | 关节限位以内的余量 |
| `max_joint_step_rad` | 速度限制 / 控制频率 | 每个节拍的最大关节步长 |
| `max_eef_step_m` | `0.02` | 每个节拍中各轴的最大笛卡尔步长 |
| `workspace` | 无 | 驱动基坐标系中可选的 `x`、`y`、`z` 边界 |
| `max_violations` | `5` | 连续命令被限幅达到此次数后停止回合 |
| `stale_ms` | `300.0` | 缺少目标持续达到此时间后调用保持 |

`dry_run` 会跳过常规动作命令，但仍可能让驱动执行保持。配置文件可以指定其他初始模式，因此测试时请显式传入 `--mode dry_run` 或 `mode="dry_run"`。只有配置中的组件全是模拟组件，才不会访问真实硬件。
