---
title: "错误与关闭代码"
description: "区分 HTTP 访问失败、协议错误和 WebSocket 连接关闭。"
---

先判断错误出在哪一步：建立 WebSocket 之前、握手期间，还是发送消息后。观测格式错误与身份验证或网络故障的处理方式不同。

## HTTP 失败

| 状态 | 常见原因 |
| --- | --- |
| `400` | `robot_id` 缺失或无效；网关无法构建所请求的目录契约 |
| `401` | 密钥缺失、无效或已过期。使用机器人密钥访问权限范围外的 `robot_id` 或路由时也可能收到此响应；目录还可能对已暂停的租户返回该状态。 |
| `403` | 已识别的密钥无权访问所请求的模型或机器人；已暂停的租户无法打开推理会话 |
| `404` | 模型未知、缺少形态卡、旧版网关未提供该端点，或模型未提供 `/act` |
| `429` | 租户已达并发会话上限或月度配额 |
| `503` | 路由暂时不可用，或网关尚未加载租户密钥 |

网关的 HTTP 错误响应体包含 `error` 字符串。Python SDK 在 WebSocket 升级被拒时抛出 `GatewayRefused`，在目录请求失败时抛出 `CatalogError`。请查看 `exc.status` 和 `exc.message`。如果响应提供了错误码或请求 ID，还可以查看 `exc.code` 和 `exc.request_id`。用[密钥身份检查](catalog.md#check-your-key)区分密钥填错、绑定不符和权限不足。

WebSocket 升级先检查权限，再判断模型路由是否存在。因此路由 ID 拼写错误时，可能收到 `401` 或 `403`，而非 `404`。连接前先在有权访问的 HTTP 目录里核对准确的路由 ID。

## 二进制协议错误

```python
{
    "type": "error",
    "code": "bad_obs",
    "message": "observation does not match the handshake",
    "problems": ["missing image 'front'"],
}
```

| 代码 | 含义与后续操作 |
| --- | --- |
| `bad_hello` | 握手结构无效；修正声明后开启新会话 |
| `incompatible` | 能力或身份不匹配；检查 `problems` 后再开启新会话 |
| `unknown_model` | 路由不存在。请在模型目录中核对路由 ID。 |
| `unavailable_model` | 路由没有可用后端或缺少 `/act` 适配器。 |
| `selection_stale` | 选模期间路由发生变化。刷新目录后重新选模。 |
| `forbidden` | 核对密钥、租户状态和模型权限。切换模型时若提示并发已满，先释放空闲会话。 |
| `quota` | 本月请求额度已用尽。请联系租户管理员核对额度。 |
| `tenant_sessions` | 租户并发会话数达到上限。先释放空闲会话。 |
| `backend_saturated` | 后端容量已满。降低并发，稍后重试。 |
| `draining` | 网关已停止接收新会话。请稍后重连。 |
| `backend_unavailable` | 网关无法连接后端。若持续失败，请提供路由和发生时间。 |
| `backend_handshake` | 后端握手失败。请服务方核对模型协议和配置。 |
| `bad_frame` | 检查 MessagePack 编码和消息类型 `type`。 |
| `bad_obs` | 观测校验或转换失败。请对照 `server_hello.requires` 检查输入。 |
| `model_error` | 模型返回错误，或网关无法将输出转换为动作。 |
| `backend_failed` | 推理或重置期间后端断连、超时或调用失败。 |

`PolicyClient` 收到 `error` 回复时会抛出 `ProtocolError`。请检查 `exc.code`、`exc.message` 和 `exc.problems`。仅当回复包含供应商诊断信息时，才能通过 `exc.provider_error` 查看。收到 `bad_frame`、`bad_obs` 或 `model_error` 后，会话通常仍然打开。收到 `backend_failed` 后，请关闭客户端，待服务恢复后新建会话并发送新观测。

如果回复提供请求 ID，失败时可读 `exc.request_id`，成功时可读 `reply.get("request_id")`。当前标准 `/act` 回复不含逐帧请求 ID，请同时保留 `session_id`、`episode_id` 和 `seq` 来定位一帧观测。

## 连接关闭代码

| 代码 | 含义 |
| --- | --- |
| `4400` | 机器人握手无效或不兼容 |
| `4401` | 租户密钥已撤销、已过期，或该租户已被暂停 |
| `4409` | 另一个会话已占用该机器人 ID（租户密钥按租户区分） |
| `1008` | 升级后重新检查访问权限时，请求已不再获准 |
| `1011` | 服务端无法继续处理。若关闭前收到错误帧，先查看该帧。 |
| `1012` | 网关正在重启。恢复后重新连接。 |
| `1013` | 暂时无法接入。根据关闭原因检查配额、并发上限、后端容量或网关排空状态。 |

密钥撤销后、网关下次刷新凭据前，已建立的会话仍可能收到回复。收到 `4401` 表示会话已经关闭，重新连接前先确认访问权限。

SDK 会将超时和传输异常交给应用处理，不会自动重连或重试。如果无法确定请求的结果，先关闭连接。确认可以恢复后，再建立新会话并发送新的观测。收到 `stop` 时，SDK 不会抛出 `ProtocolError`，应用要自行处理这条回复并结束回合。参见[可靠性](../guides/reliability.md)。
