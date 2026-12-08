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

路由对机器人形态有限制时，`embodiments` 会列出允许的形态 ID。如果值为 `null`，说明路由没有列出允许的形态，仍需通过握手确认兼容性。`client_sdk` 说明路由对客户端集成的约定，不能当作软件下载地址，也不能据此判定客户端兼容。

要缩小列表范围并检查某条路由：

```bash
robotctl models --gateway "$MAAS_GATEWAY" --embodiment YOUR_EMBODIMENT
robotctl models --gateway "$MAAS_GATEWAY" --embodiment YOUR_EMBODIMENT --model "$MAAS_MODEL"
```

查询目录详情和发起推理时，都要指定同一个形态 ID。列表接口按已声明的允许列表筛选；即使详情查询成功，也不能确认路由接受这个形态。请参阅[目录行为](../api/catalog.md)。

## 检查契约

先看 `requires.images` 中的相机角色和尺寸 `[height, width]`，再看 `requires.state` 需要哪些实测字段。返回目标的规格见 `provides.space`、`provides.fields`、`provides.horizon` 和 `provides.control_hz`。

契约还可能包含 `requires.sensors`，列出必需的传感器名称和通道。选定的网关和路由都要支持自定义相机角色和传感器，才能使用这些输入。仅更新客户端不会让托管模型接受这些输入。请参阅[传感器输入](../guides/sensors.md)。

详情响应可能包含模型卡，里面有模型说明和客户端集成提示。记下路由 ID 和契约修订版本，方便复现这次集成。目录里的预测时域是元数据，可能只是暂定值。会话契约以 `server_hello` 为准，行数以实际返回的数组为准。

本指南不列出固定的公开模型，也不保证路由可用。如果找不到预期的路由，向 Baigong 对接人核对准确的路由 ID 和密钥权限。发送观测前，按[兼容性](compatibility.md)一节检查。
