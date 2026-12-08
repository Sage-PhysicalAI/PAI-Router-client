---
title: "Catalog"
description: "通过 Python 发现授权路由、检查契约，并在不发送观测的情况下验证连接。"
---

创建 [PolicyClient](policy-client.md) 之前，可以用 `Catalog` 查找有权访问的路由，查看模型对你的机器人形态要求哪些输入、会返回哪些输出。每个方法都发出一次带认证的阻塞式 HTTP 请求，将响应解码为字典或字典列表。

这里介绍的是独立客户端 0.2 版中的 `vla_maas_robot.catalog`，版本以[安装说明](../installation.md)为准。可以从源码工作副本或已安装的 SDK 使用这个接口。访问托管服务仍需另行获得账户、API 密钥和模型路由。客户端的 `MockGateway` 只处理推理消息，没有 HTTP 目录接口。

## 连接选项与方法

从 `vla_maas_robot.catalog` 导入 `Catalog` 和 `CatalogError`。接口如下：

```python
class Catalog:
    def __init__(
        self, gateway_url: str, api_key: str | None,
        timeout_s: float = 10.0,
    ) -> None: ...

    def whoami(self) -> dict: ...
    def models(self, embodiment: str | None = None) -> list[dict]: ...
    def model(self, model: str, embodiment: str | None = None) -> dict: ...
    def embodiments(self) -> list[dict]: ...
    def embodiment(self, embodiment: str) -> dict: ...
```

`gateway_url` 必须以 `https://`、`http://`、`wss://` 或 `ws://` 开头。查询目录时，客户端会把 WebSocket 协议换成对应的 HTTP 协议。请填入分配给你的服务根地址。客户端使用主机和端口，忽略 URL 路径（包括自定义前缀）、查询参数和片段。

请传入已签发的 API 密钥，客户端会发送 `Authorization: Api-Key ...` 请求头。Python 接口允许传入 `None`，但托管服务仍要求认证。`timeout_s` 会传给发起 HTTP 请求的函数。

`whoami()` 返回当前密钥的[身份与访问权限](../api/catalog.md#check-your-key)。如果抛出状态为 `404` 或 `401` 的 `CatalogError`，请用同一个密钥尝试 `models()`。如果访问成功，请向 Baigong 对接人确认机器人 ID。

`models()` 返回响应中 `models` 字段的列表。传入机器人形态可以筛选路由。`model()` 返回路由详情字典；传入机器人形态时，详情会包含该形态对应的要求。`embodiments()` 返回机器人形态列表，`embodiment()` 返回一张形态卡。这些方法返回元数据，不返回带类型的模型对象或缓存结果。字段和 HTTP 状态码见[目录 API 参考](../api/catalog.md)。

即使机器人不满足路由的要求，没有明确限定机器人形态的路由也可能出现在筛选结果里。请选用分配给你的路由，连接前先看详情；列表的第一项未必就是你的路由。调用 `model()` 和随后连接时，都要明确传入同一个形态 ID。有些路由没有形态卡；如果服务不识别传入的形态，详情接口可能返回基础契约。具体见[目录 API](../api/catalog.md)。如果连接前发现路由已不在列表里，先刷新目录并确认权限。

## 查看路由，再验证握手

把实际接入的机器人能力写入配置文件。以六关节 Piper 为例，`capabilities.json` 可以这样写：

```json
{
  "embodiment": "piper",
  "dof": 6,
  "images": ["front", "wrist"],
  "state": ["joint_pos", "gripper"],
  "action_spaces": ["joint_pos"],
  "image_encodings": ["raw"],
  "field_dims": {"gripper": 1},
  "action_fields": ["gripper"]
}
```

接入其他机器人时，请按实际能力填写。程序直接读取文件中的声明，不会根据模型要求推断机器人的能力。按[服务访问](../access.md)设置三个 `MAAS_*` 变量，然后登录或通过 `VLA_MAAS_API_KEY` 提供密钥。将程序保存为 `inspect_catalog.py`，再运行 `python inspect_catalog.py capabilities.json`。

```python
import argparse
import json
import os
from pathlib import Path

from vla_maas_protocol import (
    PROTOCOL, ProtocolError, RobotHello, ServerHello, compatibility_problems,
)
from vla_maas_robot.catalog import Catalog, CatalogError
from vla_maas_robot.client import GatewayRefused, PolicyClient
from vla_maas_robot.credentials import resolve_key


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("capabilities", type=Path)
    args = parser.parse_args()
    gateway = os.environ["MAAS_GATEWAY"]
    api_key = resolve_key(gateway)
    if not api_key:
        raise ValueError('Run robotctl login --gateway "$MAAS_GATEWAY" or set VLA_MAAS_API_KEY')
    model = os.environ["MAAS_MODEL"]
    robot_id = os.environ["MAAS_ROBOT_ID"]
    capabilities = json.loads(args.capabilities.read_text())
    hello = RobotHello(robot_id=robot_id, **capabilities)
    problems = hello.problems()
    if problems:
        raise ValueError("; ".join(problems))

    catalog = Catalog(gateway, api_key, timeout_s=10.0)
    routes = catalog.models(embodiment=hello.embodiment)
    print("Visible route IDs:", [row["id"] for row in routes])
    if model not in {row["id"] for row in routes}:
        raise ValueError("Assigned route is not visible for this embodiment")
    detail = catalog.model(model, embodiment=hello.embodiment)
    if not detail.get("act"):
        raise ValueError("This route does not expose standard inference")

    try:
        card = catalog.embodiment(hello.embodiment)
    except CatalogError as exc:
        if exc.status != 404:
            raise
        print("No embodiment card; using the supplied capabilities.")
    else:
        if card["dof"] != hello.dof:
            raise ValueError("Declared joint count differs from the embodiment card")

    advertised = ServerHello.from_wire({
        "type": "server_hello",
        "model": model,
        "protocol": PROTOCOL,
        "requires": detail["requires"],
        "provides": detail["provides"],
    })
    problems = compatibility_problems(advertised, hello)
    if problems:
        raise ValueError("Catalog mismatch: " + "; ".join(problems))

    client = PolicyClient(
        gateway=gateway, model=model, robot_id=robot_id,
        api_key=api_key, embodiment=hello.embodiment,
    )
    try:
        server = client.connect(hello)
        problems = compatibility_problems(server, client.hello)
        if problems:
            raise ValueError("Session mismatch: " + "; ".join(problems))
        print("Session:", client.session_id)
        print("Requires:", server.requires)
        print("Provides:", server.provides)
        print("Handshake complete; no observations or motor commands sent.")
    finally:
        client.close()


if __name__ == "__main__":
    try:
        main()
    except CatalogError as exc:
        category = f"HTTP {exc.status}" if exc.status is not None else "network"
        raise SystemExit(f"Catalog {category} failure: {exc}") from exc
    except GatewayRefused as exc:
        raise SystemExit(str(exc)) from exc
    except ProtocolError as exc:
        raise SystemExit(f"Handshake rejected: {exc}") from exc
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
```

目录反映的是查询时的信息，实际契约以会话握手为准。脚本会检查已注册的形态卡；标准路由没有形态卡时也可以连接。检查通过只说明声明兼容。相机标定是否正确、观测是否有效、配置是否适合当前任务，都要另外验证。程序打开真实会话后会立即关闭，不发送推理请求。请使用分配给你且当前没有连接的机器人 ID。

## 理解故障

`CatalogError` 继承 `RuntimeError`。请求遭拒时，`status` 是 HTTP 状态码；连接失败时则是 `None`。可以用 `str(exc)` 查看详情。遇到 `403`，检查访问权限；遇到 `404`，核对请求的 ID。URL 协议无效会引发 `ValueError`。响应不是有效的 JSON 或结构不符时，可能引发解码或查找异常，未必是 `CatalogError`。

连接阶段还可能抛出 `GatewayRefused`（HTTP 升级被拒绝）、`ProtocolError`（收到二进制错误回复）、WebSocket 异常或超时异常。两个客户端都不会自动重试或重连。先修正输入或权限问题，再重试。如果无法确定会话结果，按[恢复指南](../guides/reliability.md)处理。核对所选路由的契约后，可以继续做[首次推理](../tutorials/maas-101.md)。
