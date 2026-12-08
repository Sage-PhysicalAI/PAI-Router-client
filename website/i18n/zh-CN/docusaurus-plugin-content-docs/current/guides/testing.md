---
title: "测试集成"
description: "在使用硬件或托管模型前检查组件接口，并演练完整客户端流程。"
---

先全部使用模拟组件，以免测试错误影响硬件。检查组件接口后，在本地跑一次模拟会话，再核对托管服务的契约。

## 检查组件接口

`vla_maas_robot.testing` 的检查函数返回一个 `Result` 对象列表，每个对象都包含 `check`、`ok` 和 `detail`。`assert_ok(results)` 会在检查失败时抛出 `ConformanceError`，并列出失败项。这些辅助函数可用于测试或小型诊断程序：

```python
from vla_maas_robot.cameras import MockCamera
from vla_maas_robot.drivers.mock import MockDriver
from vla_maas_robot.sensors import MockSensor
from vla_maas_robot.testing import (
    assert_ok, check_camera, check_driver, check_sensor,
)

checks = {
    "driver": check_driver(MockDriver()),
    "camera": check_camera(MockCamera()),
    "sensor": check_sensor(MockSensor(channels={"force": [3]})),
}
for name, results in checks.items():
    assert_ok(results)
    print(name, "checks passed")
```

示例只创建和关闭模拟组件。测试自己的组件类时，检查会打开这些类使用的设备。

| 辅助函数 | 检查内容与默认选项 |
| --- | --- |
| `check_spec(spec)` | 关节和速度维度、支持的模式、限位、夹爪范围、原生频率 |
| `check_driver(driver, *, command=False, reads=5, control_hz=30.0)` | 连接、读取、关闭；首次状态的字段和限位；时间戳递增 |
| `check_camera(camera, *, frames=5, timeout_s=5.0)` | 启动、读取、停止；RGB 数组布局；不同帧的时间戳 |
| `check_sensor(sensor, *, samples=5, timeout_s=5.0)` | 启动、读取、停止；有限数值数组；声明的通道形状；不同样本的时间戳 |

驱动检查默认不发命令。设为 `command=True` 后，检查会在驱动支持时将当前实测关节位置作为目标发给驱动，并调用保持。Python 不会要求确认，检查也不会调用回零。即使目标是实测位姿，这个选项仍会访问执行器。接口检查无法证明没有碰撞、物理标定正确或设备能可靠地维持力矩。

## 在本地测试完整机器人配置文件

用[配置参考](../sdk/robot-file.md)中只包含模拟组件的文件运行检查：

```bash
robotctl selftest --robot mock.yaml
```

`selftest` 不需要网关。它会报告各组件的结果，有检查失败时以非零状态退出。它会访问配置文件指定的组件，因此用真实机械臂的配置检查时也会访问硬件。`--command` 启用命令和保持检查；除非传入 `--yes`，否则会请求确认。检查新配置时请使用默认形式。

## 演练握手与控制循环

Python 模拟网关绑定一个可用的本地回环端口，并在上下文结束时关闭：

```python
from vla_maas_robot import Robot
from vla_maas_robot.testing import MockGateway

with MockGateway(images={"front": [224, 224]}) as gateway:
    with Robot(
        "mock-test-01",
        driver={"kind": "mock", "dof": 6},
        cameras={"front": {"kind": "mock", "width": 224, "height": 224}},
        gateway=gateway.url,
        model="mock",
    ) as robot:
        summary = robot.run_episode("hold", max_steps=30, mode="dry_run")
    assert summary["ticks"] == 30
    assert summary["commands_sent"] == 0
    assert summary["inferences"] > 0
    assert summary["stopped"] is None
    assert gateway.received[0]["type"] == "robot_hello"
print("Mock client path passed")
```

`MockGateway(images=None, state=None, space="joint_pos", horizon=10, control_hz=30.0, host="127.0.0.1", port=0, model="mock", api_key=None, sensors=None)` 声明所需输入和合成输出的时序。它检查握手兼容性、必需输入是否齐全、状态形状，以及必需传感器的形状和数值是否有限。对于图像，它只检查角色是否存在，不校验像素、编码或尺寸。观测包含所需位姿和夹爪状态时，模拟网关会在绝对动作块的每一行重复这些数值。`received` 记录收到的消息。可选的 `api_key` 用于检查请求头；`sensors={"wrist_ft": ["force"]}` 增加一个必需的传感器通道。

模拟网关不实现 HTTP 目录端点，也不包含训练过的策略。模拟的 `server_ms` 和本地耗时不能用来衡量模型性能。即使模拟网关只是重复当前位姿，也不能据此判断在未经验证的硬件上执行这些目标是否安全。仍要检查转换、标定和驱动行为。

## 继续检查托管连接与故障处理

先在目录里查看有权访问的模型契约，再用 `robotctl check` 检查已配置的集成。如果只想验证推理，按[快速开始](../tutorials/maas-101.md)发送录制好的观测。所有初始回合都请显式使用 `dry_run`。

让硬件执行动作前，先用模拟组件测试超时、断开连接、无效目标、服务停止和本地停止。要测试某种故障，使用能模拟该故障的测试组件。内置 `MockGateway` 收到有效观测时会返回位姿目标。按照[真实机械臂流程](real-arm.md)确认实际驱动在保持或关闭时的行为。`dry_run` 会抑制常规动作命令，但仍可能调用保持。会话恢复检查请参阅[可靠性](reliability.md)。
