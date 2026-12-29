---
title: "PolicyClient"
description: "阻塞式 Python 连接、请求、生命周期和耗时接口参考。"
---

`PolicyClient` 是 `maas-robot/2` 的阻塞式 Python 客户端，负责处理 WebSocket URL、认证请求头、MessagePack 编码和握手。应用自行构造观测并处理响应。

这个接口随独立的 [MaaS-client 安装包](../installation.md)提供，适合已经有控制器或需要自定义协议接入的应用。[`Robot`](robot.md) 会管理驱动、相机、传感器和控制循环，打开和关闭的方式也不同。它的硬件适配器只覆盖传输协议的部分能力。

```python
class PolicyClient:
    def __init__(
        self,
        gateway: str,
        model: str,
        robot_id: str,
        api_key: str | None,
        embodiment: str | None = None,
        open_timeout_s: float = 10.0,
        request_timeout_s: float | None = None,
    ) -> None: ...
```

用 `from vla_maas_robot.client import PolicyClient` 导入客户端。`gateway` 接受 HTTPS、HTTP、WSS 或 WS 地址，客户端会把 HTTP 协议换成对应的 WebSocket 协议。连接远程服务时，请使用提供给你的安全服务根地址，客户端会补上推理路径，并在握手前按 `embodiment` 请求相应的契约。请直接传入已签发的密钥。`Robot` 和 `robotctl` 能从环境变量或本地登录记录查找密钥，`PolicyClient` 不会查找这些来源。只有本地模拟网关等不要求认证的网关才适合传入 `None`。

客户端默认等待每条握手响应 5 秒。握手成功后，客户端使用当前模型的 `ready.inference_timeout_s`。字段缺失或无效时回退到 5 秒。显式设置的 `request_timeout_s` 在所有模型和握手过程中均优先。网关下发的秒数必须大于 0 且不超过 300。网关拒绝切换时，客户端沿用原模型的超时时间。

## 方法

| 方法 | 结果与行为 |
| --- | --- |
| `connect(hello: RobotHello) -> ServerHello` | 打开连接、接收契约、发送能力声明，并等待 `ready` |
| `request(msg: dict) -> dict` | 发送一条消息并等待一个响应；收到 `error` 响应时抛出异常 |
| `reset() -> None` | 发送策略状态重置，并等待响应；不会使机器人回零 |
| `episode_result(success: bool) -> None` | 报告回合结果，并等待响应 |
| `select_model(model, hello) -> ServerHello` | 在回合之间复用当前连接选择模型，重新协商实际数据要求 |
| `close() -> None` | 释放连接 |

即使请求失败，也要关闭连接：

```python
try:
    server = client.connect(hello)
    reply = client.request(observation)
    # Check reply['type']; a stop is returned as a normal dict.
finally:
    client.close()
```

`hello` 和 `observation` 都要符合分配给你的机器人契约。写法见[完整示例](../examples/recorded-observation.md)。

## 为当前会话声明能力

`connect()` 和 `select_model()` 上报全部已声明的相机角色。`request()` 只发送当前模型需要的图像和历史帧，缺失必需视角会在发送前报错。传感器只上报名列 `requires.sensors` 的设备，保留原先声明的通道和形状。连接后查看 `client.hello` 即可核对实际声明。

请按实际会话契约发送所需读数。握手协商不会补齐缺失的相机或传感器，也不会校验观测数值。已有契约如果不需要传感器，在旧网关上仍可使用。契约要求传感器时，客户端和网关都得支持新增字段。详见[传感器输入](../guides/sensors.md)。

## 检查属性

连接后，可以从 `server` 读取解析后的握手信息，从 `session_id` 读取会话 ID。`ready` 保存就绪消息，也保留随消息返回的可选修订信息。每次请求完成后，`last_rtt_ms` 记录请求耗时。如果响应带有 `server_ms`，可从 `last_server_ms` 读取该值。

`GatewayRefused` 可从 `vla_maas_robot.client` 导入。它继承自 `ConnectionError`，表示 HTTP 服务拒绝 WebSocket 升级请求，带有 `status` 和 `message`。如果网关返回了错误码和请求 ID，还可以读取 `exc.code` 和 `exc.request_id`。`ProtocolError` 表示连接打开后服务返回的 `error` 帧。应用也需要处理传输和超时异常。`reset()` 和 `episode_result()` 收到 `error` 会抛出异常，其余响应会被丢弃；如需自行检查 `ok`，请使用 `request()`。

`select_model` 接收机器人完整能力声明，并返回所选模型的真实约定；调用方应重新配置适配器。
选模不能与推理并行。请求超时会关闭连接，避免迟到回复混入下一次握手。
新握手前的明确拒绝保留原模型；`robotctl task` 切换失败时会退出并关闭任务连接。

客户端不会校验返回的动作数组，也不实现自动重试、重连、异步接口或上下文管理器 API。等当前请求结束后再发下一条。连接出错时，先关闭连接，再尝试恢复。详见[可靠性](../guides/reliability.md)。
