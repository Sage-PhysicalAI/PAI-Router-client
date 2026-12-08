---
title: "简介"
description: "将机器人应用接入托管的 Baigong 策略 API。"
---

Baigong 提供机器人策略的推理服务。应用发送相机图像、机器人实测状态和任务指令，Baigong 返回一段动作目标。怎么检查这些目标、是否执行，由本地控制器决定。

用于接入机器人的 Python SDK 位于 [PJ-EAI/MaaS-client](https://github.com/PJ-EAI/MaaS-client)，包含通信协议、驱动、相机和传感器组件，以及控制循环和测试工具。网关和模型在独立的 Baigong 服务端运行。安装 SDK 不会在本地安装模型，也不会开通模型路由的访问权限。

文档中的示例使用提交 `78f9b2ed595d5e64db47bfb80d7e00b5c259beb7` 中的 SDK。`vla-maas-robot` 和 `vla-maas-protocol` 的版本均为 `0.2.0`，采用 MIT 许可证。拿到客户端后，按[安装指南](installation.md)操作。

## 请求流程

1. 查询 HTTP 目录，找到当前 API 密钥可以访问的模型路由。
2. 查看这条路由对你的机器人有哪些要求：相机、状态字段、动作空间和时序。
3. 建立 WebSocket 会话，验证身份，并在握手时确认会话支持哪些能力。
4. 发送一条观测，等服务返回结果。
5. 查看返回的目标。如果要交给本地控制循环，先验证这些目标。

推理使用持续打开的 WebSocket 连接，以二进制 MessagePack 消息传输兼容 NumPy 的数组。HTTP 接口用于查询可用模型和机器人类型（embodiment），不接收推理请求。

用 [`Robot`](sdk/robot.md) 可以组装驱动、相机和传感器，管理连接并运行本地控制循环。如果应用已经负责采集观测和执行动作，可以用 [`PolicyClient`](sdk/policy-client.md) 处理网络通信。两者都使用 `maas-robot/1` 协议。

## 选择起点

拿到服务地址和 API 密钥后，可以跟着 [Baigong 101](tutorials/maas-101.md) [安装 SDK](installation.md)、[验证密钥](access.md)，再发一次推理请求。示例只打印返回的目标，不加载机器人驱动。

如果你正在为一台机器人选模型，先看[模型兼容性](models/compatibility.md)，再核对[相机要求](guides/cameras.md)、[状态约定](guides/state.md)和[控制循环](guides/control-loop.md)。张量形状一致，只能说明数据形状对得上，不能据此判断策略是否适合你的硬件或任务。

接入新硬件时，先实现[驱动、相机和传感器接口](guides/plugins.md)，再[测试各个组件](guides/testing.md)。SDK 提供限值检查和 `dry_run` 模式。接入时仍需实现安全保持和急停，完成硬件标定，并得到操作员批准。收到符合接口约定的响应，并不代表机器人能安全完成任务。
