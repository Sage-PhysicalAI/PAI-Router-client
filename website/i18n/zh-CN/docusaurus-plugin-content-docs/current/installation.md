---
title: "安装 Python SDK"
description: "安装固定版本的 MaaS-client 软件包并验证 Python 环境。"
---

接入 `maas-robot/2` 时，请从同一份 MaaS-client 源码包或工作副本安装两个 `0.3.0` 包。

[Baigong 101](tutorials/maas-101.md) 使用旧版 SDK `0.2.0` 验证，接入当前网关请使用 `0.3.0`。

如果手上有源码包，解压后在包含 `packages/` 的目录打开终端，直接从本地安装。只有通过 Git 安装或检出代码时才需要 Git。

## 1. 创建 Python 环境

用 Python 3.10 或更新版本为应用创建独立环境。ARX X5 的厂商绑定要求 CPython 3.11。运行模拟示例不需要安装厂商组件。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip --version
```

## 2. 安装同一版本的两个包

激活虚拟环境后，在客户端目录运行：

```bash
python -m pip install ./packages/vla-maas-protocol "./packages/vla-maas-robot[jpeg]"
```

`[jpeg]` 选项安装 Pillow，用于 JPEG 编码和图像缩放。pip 获取依赖时可能需要联网。

如果使用 Git，请先克隆客户端仓库，再执行上面的安装命令。

```bash
git clone https://github.com/Sage-PhysicalAI/PAI-Router-client.git
cd PAI-Router-client
```

使用 RoboAPI 时，请安装包含回零修复的 `0.3.0`。Baigong 101 验证过的历史提交还没有 RoboAPI 驱动。[硬件所需的 RoboAPI 适配器](sdk/robot-file.md#roboapi)要另外安装。

如果切换目录前已经激活虚拟环境，继续使用即可。安装只需要客户端仓库。

## 验证环境

```bash
python -c 'from vla_maas_robot import Robot; from vla_maas_robot.client import PolicyClient; from vla_maas_protocol import RobotHello; print("SDK imports OK")'
python -m pip show vla-maas-protocol vla-maas-robot
robotctl plugins
```

这些命令验证能否导入 SDK，并列出本地可用的组件，不会连接机器人或登录 Baigong。使用当前 SDK 时，两个包都应显示 `0.3.0`。报告问题时也请附上提交号，方便定位你使用的源码。

## 硬件依赖可选

核心客户端使用 NumPy、MessagePack、PyYAML 和同步 WebSocket，不依赖 torch、vllm、网关或 GPU。两个 Python 包均采用 MIT 许可证。

| 选项 | 安装内容 | 适用场景 |
| --- | --- | --- |
| `jpeg` | Pillow | JPEG 传输和图像缩放 |
| `uvc` | OpenCV 无界面包 | USB 摄像头采集 |
| `realsense` | `pyrealsense2` | Intel RealSense 摄像头 |
| `piper` | `piper_sdk>=0.6` | AgileX Piper 驱动 |
| `quanta` | gRPC、protobuf 和 Pillow | Quanta X1 Pro 厂商 SDK 和摄像头 |

按硬件需要添加安装选项，例如用 `[piper,realsense,uvc,jpeg]` 替换 `[jpeg]`。ARX 使用厂商组件，没有 `arx` 选项。模拟组件和录制观测示例都不需要相机或机械臂 SDK。

如果导入失败，运行 `python -m pip --version`，确认 pip 和运行程序的 Python 属于同一个环境。导入成功后，按 [Baigong 101](tutorials/maas-101.md) 用服务地址和 API 密钥发一次请求。
