---
title: "Robot"
description: "组合驱动、相机和传感器，管理其生命周期，并运行策略回合。"
---

从 `vla_maas_robot` 导入 `Robot`。如果要让 SDK 运行本地控制循环，就用这个接口接入驱动、相机、传感器、协议适配器和安全过滤器。如果应用已经自行构建观测和执行动作，请用 [`PolicyClient`](policy-client.md)。

## 构造函数与组件

```python
from vla_maas_robot import Robot

robot = Robot(
    "mock-01",
    driver={"kind": "mock", "dof": 6},
    cameras={"front": {"kind": "mock", "width": 224, "height": 224}},
    sensors={"wrist_ft": {"kind": "mock", "channels": {"force": [3]}}},
    gateway="ws://127.0.0.1:9000",
    model="mock",
    request_timeout_s=None,
    control={"prefetch_threshold": 5},
    safety={"start_mode": "dry_run"},
)
```

构造函数只创建组件，不打开硬件，也不连接网关。必须传入 `driver`，`cameras` 和 `sensors` 可以省略，默认为空映射。组件可以直接传入实现相应接口的实例，也可以用含 `kind` 的配置字典指定。组件查找顺序和自定义类的用法见[插件](../guides/plugins.md)。

仅限关键字的选项为 `gateway=None`、`model=None`、`api_key=None`、`request_timeout_s=None`、`calibration=None`、`control=None` 和 `safety=None`。标定、控制和安全选项接受对应的配置对象，或[机器人配置文件参考](robot-file.md)中介绍的字典。

保留 `request_timeout_s=None` 时，每次 `connect()` 或 `use_model()` 握手成功后，客户端采用网关下发的 `ready.inference_timeout_s`。字段缺失或无效时使用 5 秒。要为所有模型和握手统一设置超时，请显式指定 `request_timeout_s`。

`Robot(...)` 在构造时查找密钥：先用非空的 `api_key`，再查 `VLA_MAAS_API_KEY`，最后查 `robotctl login` 为该网关保存的密钥。`Robot.from_config` 会将从[机器人配置文件](robot-file.md)中解析出的密钥传给构造函数。只检查本地硬件时，可以不指定网关和模型。调用 `connect()` 则必须指定两者。用 `connect()` 切换网关时，请显式传入该网关的密钥，或先确认环境变量和本地凭据会提供哪个密钥。

## 生命周期与方法

| 方法 | 行为 |
| --- | --- |
| `Robot.from_config(cfg)` | 从 `RobotConfig`、字符串路径或 `Path` 构建实例；不打开组件 |
| `open(cameras=True)` | 连接驱动并启动相机和传感器；返回当前机器人实例 |
| `close()` | 按相反顺序关闭已登记的连接和组件 |
| `snapshot()` | 返回本地 `state`、`images` 和 `sensors`；不发送推理请求 |
| `connect(gateway=None, model=None, api_key=None)` | 打开网关会话并返回 `ServerHello`；要求机器人已打开 |
| `use_model(model)` | 使用已经分配的模型；首次建立连接，后续沿用已有网关连接切换，自动配置并返回 `ServerHello` |
| `run_episode(instruction, max_steps=600, mode=None, stop=None)` | 运行一个回合并返回摘要字典 |

建议用 `with robot:` 打开组件，这样即使程序抛出异常，组件也能关闭。`open(cameras=False)` 会跳过相机和传感器。只检查驱动时，用 `robot.driver.read_state()`。`snapshot()` 会读取所有已配置的组件，调用前要先启动这些组件。快照用 `RobotState` 表示状态，图像和传感器读数则带有时间戳，格式为 `(timestamp, reading)`。

调用 `run_episode` 前需要先用 `open()` 打开机器人。回合开始时，如尚未连接网关，方法会调用 `connect()`。没有 `Robot.run()` 方法。可选参数 `stop` 是一个 `threading.Event`，其他线程可以设置这个事件来请求提前停止。循环会在每个节拍开始时检查它，因此不会打断正在执行的节拍，也不会中断首次推理的等待。详见[控制循环](../guides/control-loop.md)。

## 在回合之间使用已分配的模型

Baigong 已分配各回合的模型后，在回合之间调用 `use_model(model)`。SDK 内部完成握手，并更新模型要求的图像、传感器和动作格式；这个方法不调用规划器，也不重新评分选模。首次调用会建立网关连接，因此可以省略前置的 `connect()`。

```python
# robot 已配置；model_a 和 model_b 是 Baigong 提前分配的模型路由名。
with robot:
    robot.use_model(model_a)
    first = robot.run_episode("pick up the cube", max_steps=400, mode="dry_run")

    robot.use_model(model_b)
    second = robot.run_episode("place the cube in the tray", max_steps=400, mode="dry_run")
```

两个模型共用一条客户端到 Baigong 的 WebSocket，Baigong 为这个客户端维护后端连接缓存。重复调用 `use_model()`，包括使用同一模型，都会通过这条连接完成格式协商，不会新建客户端连接。原有的 `connect()` 后调用 `run_episode()` 的方式仍然有效。

只在上一个回合结束后调用 `use_model()`。模型切换被拒绝时会抛出异常，应停止该子任务，避免把它的指令交给上一个模型执行。回合返回的摘要是执行信息，并非物理任务成功标签；仍需判断子任务结果并通过 `TaskClient.result()` 上报。

上报任务结果时，把回合摘要传给 `metrics`。其中的 `model_version` 来自实际执行连接的握手，任务规划后即使模型升级，结果也会归入真正执行的版本。未提供版本的结果记为未知，不参与具体版本的选模评分。

## 完整模拟回合

```python
from vla_maas_robot import Robot
from vla_maas_robot.testing import MockGateway

with MockGateway(
    images={"front": [224, 224]},
    sensors={"wrist_ft": ["force"]},
) as gateway:
    with Robot(
        "mock-01",
        driver={"kind": "mock", "dof": 6},
        cameras={"front": {"kind": "mock", "width": 224, "height": 224}},
        sensors={"wrist_ft": {"kind": "mock", "channels": {"force": [3]}}},
        gateway=gateway.url,
        model="mock",
    ) as robot:
        reading = robot.snapshot()
        print("Measured joints:", reading["state"].joint_pos)
        server = robot.connect()
        print("Required sensors:", server.requires.sensors)
        summary = robot.run_episode("hold", max_steps=30, mode="dry_run")
        print("Commands sent:", summary["commands_sent"])
        print("Stopped:", summary["stopped"])
```

示例中的数据都是合成的。模拟网关返回让机器人保持当前位姿的目标。回合正常结束时，摘要显示没有发送动作命令，也没有提前停止。这个示例能验证哪些行为，见[测试指南](../guides/testing.md)。

## 模式、校验与适用范围

`mode=None` 使用 `safety.start_mode`，其初始值为 `dry_run`。首次测试时始终显式指定 `mode="dry_run"`。`slow` 和 `live` 可能驱动真实硬件运动，而此 Python API 不会请求操作员确认。

适配器负责转换夹爪单位、应用已配置的单臂末端位姿标定，并调整所需图像的尺寸。在把动作交给安全过滤器之前，适配器还会检查动作空间、绝对模式、机械臂维度以及动作数值是否有限。安全过滤器按配置施加限制。碰撞风险、标定、驱动行为以及配置是否适合当前任务，仍需单独验证。`dry_run` 跳过常规的 `driver.command` 调用，但遇到错误、数据过期或回合停止时，仍可能调用 `driver.hold`。

单个夹爪可以用标量表示。驱动设置 `RobotSpec.gripper_channels` 后，也可以用向量表示多个夹爪。Quanta X1 Pro 驱动就把双臂关节放进同一个向量，并使用两个夹爪通道。这个接口最多处理一个含七个元素的末端位姿，也无法读取移动底盘的状态或向底盘下发命令。需要这些字段时，请使用[底层消息](messages.md)和自己的控制器。

返回的摘要包括控制节拍数、推理次数、已发送命令数、欠载次数、保持次数、丢弃行数、耗时、图像时间偏差警告、`stopped`、`mode` 和安全限幅次数。其含义见[控制循环指南](../guides/control-loop.md)。
