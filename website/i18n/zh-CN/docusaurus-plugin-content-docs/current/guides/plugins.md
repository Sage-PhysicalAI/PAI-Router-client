---
title: "开发驱动、相机和传感器"
description: "通过 Python 对象、运行时注册或已安装插件接入自己的组件类。"
---

在机器人 PC 上，用 `RobotDriver` 读取状态和下发命令，用 `Camera` 采集 RGB 图像，用 `Sensor` 获取其他读数。可以在自己的包里实现这些接口，封装现有的厂商 SDK，无需修改 MaaS-client 或导入网关和模型引擎代码。

## 从内存驱动开始

接入厂商 SDK 前，可以用下面这个双关节模拟驱动熟悉接口。示例不会打开或控制任何设备。

```python
import time
import numpy as np
from vla_maas_robot import Robot, RobotDriver, RobotState, make_spec, register_driver


class DemoDriver(RobotDriver):
    def __init__(self):
        self._q = np.zeros(2)
        self.spec = make_spec(
            "demo", 2,
            joint_limits=[[-1.0, 1.0], [-1.0, 1.0]],
            max_joint_vel=0.2,
            has_eef_pose=False,
            has_gripper=False,
        )

    def connect(self):
        pass

    def read_state(self):
        return RobotState(t=time.monotonic(), joint_pos=self._q.copy(), joint_vel=np.zeros_like(self._q))

    def command(self, cmd):
        self._q = np.asarray(cmd.target).copy()

    def hold(self):
        pass

    def home(self):
        self._q[:] = 0.0

    def close(self):
        pass


register_driver("demo", DemoDriver)
with Robot("demo-01", driver={"kind": "demo"}) as robot:
    print(robot.snapshot()["state"].joint_pos)
```

最后一行打印两个关节的位置，均为零。读取本地快照不需要网关。实现真实驱动时，要声明实际限位和支持的模式，返回单调时间戳，数据单位用弧度、米和秒。`command` 接收绝对目标。末端执行器位姿为 XYZ 加 XYZW 四元数。如果模型和硬件使用不同的坐标系，请在驱动里转换上报的位姿和下发的目标。夹爪读数使用驱动声明的原始范围；适配器负责协议归一化。

内置握手会声明 `joint_pos` 和 `joint_vel`。如果驱动拿不到关节速度，可以选择不需要该字段的路由，或用 `PolicyClient` 如实声明支持的字段。不要用恒定速度代替实测值。请按硬件实际能力设置 `has_eef_pose` 和 `has_gripper`。对于多个夹爪，设置 `gripper_channels=N`，并在 `RobotState.gripper` 和 `Command.gripper` 中使用长度为 `N` 的 NumPy 向量；读数与目标的通道顺序必须一致。各通道共用驱动的原始范围及配置的夹爪标定。

`command` 必须在一个控制节拍内返回。如果厂商的控制循环频率更高，把它封装在这个方法后面。`hold`、`home` 和 `close` 必须实现真实硬件所需的行为；上面的模拟驱动只提供了占位方法。对于基于函数的 SDK，`FunctionDriver(spec, read_state, command, hold=None, home=None, connect=None, close=None)` 提供相同接口。请实现适合实际设备的保持行为。默认会将当前关节位置作为命令目标发给机械臂，这种做法不适用于所有机器人。

## 用函数构建相机和传感器

```python
import time
import numpy as np
from vla_maas_robot import FunctionCamera, FunctionSensor, Robot


def grab():
    time.sleep(1.0 / 30.0)
    return np.zeros((224, 224, 3), dtype=np.uint8)


with Robot(
    "mock-components",
    driver={"kind": "mock"},
    cameras={"side": FunctionCamera(grab)},
    sensors={
        "wrist_ft": FunctionSensor(
            lambda: {"force": np.zeros(3, dtype=np.float32)},
            channels={"force": (3,)},
            rate_hz=100.0,
        )
    },
) as robot:
    reading = robot.snapshot()
    print(reading["images"]["side"][1].shape)
    print(reading["sensors"]["wrist_ft"][1]["force"])
```

这个示例同样只使用合成数据。相机的 `grab()` 返回下一帧 RGB `uint8[H,W,3]` 图像；传感器的 `sample()` 返回带名称的数组。可以在子类中实现可选的 `open` 和 `release` 方法，或把这两个函数传给封装类。基类为每个组件启动独立线程。调用 `read()` 可获取最近一次结果及其时间戳。详见[相机准备](cameras.md)和[传感器契约](sensors.md)。

## 在其他进程中使用组件类型

运行时注册只影响当前 Python 进程。要让 `robotctl` 或其他应用找到组件，安装一个声明了入口点的包。如果将上面的驱动保存为 `maas_demo/driver.py`，可以通过以下方式注册：

```toml
[project.entry-points."vla_maas_robot.drivers"]
demo = "maas_demo.driver:DemoDriver"
```

相机和传感器包分别使用 `vla_maas_robot.cameras` 和 `vla_maas_robot.sensors`。机器人配置文件也可以通过 `kind: maas_demo.driver:DemoDriver` 直接指定类。其余组件键会作为关键字参数传给构造函数，相机的 `crop` 则由客户端处理。

客户端按这个顺序查找组件：运行时注册、内置组件、已安装的入口点、直接导入路径。`robotctl plugins` 会列出能找到的名称及其来源。即使列表中有内置组件，也可能还没安装对应的可选厂商 SDK。

以下命令生成一个包骨架，包含三类组件、机器人配置文件和接口一致性测试：

```bash
robotctl scaffold --name myarm --dof 6 --out maas-myarm
python -m pip install -e 'maas-myarm[test]'
cd maas-myarm
python -m pytest -q
```

生成的测试在模拟桩上就能通过。替换标出的 SDK 调用时，保留有实际意义的限位和单位。先运行[组件检查](testing.md)，再按[机器人集成指南](robot-integration.md)接入机器人。模拟测试通过并不能证明真实硬件已经验证。
