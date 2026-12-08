---
title: "服务访问"
description: "使用提供的服务地址验证 API key，并发现可用的模型路由。"
---

[安装 Python SDK](installation.md) 后，用拿到的服务地址和 API 密钥验证身份，再查询可用的模型路由。这个过程不需要机器人或服务端仓库，也不会上传图像或发起推理。

## 1. 设置服务基础地址

把 `https://YOUR_SUPPLIED_SERVICE_HOST` 换成你拿到的服务根地址，也就是协议、主机名和端口（如果有）。不用加 `/v1/robot/.../act` 或 `/v1/models`，SDK 会拼上接口路径。Python 目录客户端会去掉路径前缀。如果服务地址必须带前缀，请向接入方确认支持的根地址。远程服务用 HTTPS 或 WSS；本地模拟服务可以用 `http://127.0.0.1:PORT`。

```bash
export MAAS_GATEWAY='https://YOUR_SUPPLIED_SERVICE_HOST'
```

## 2. 验证 key

```bash
robotctl login --gateway "$MAAS_GATEWAY"
robotctl whoami --gateway "$MAAS_GATEWAY" --json
```

出现提示时粘贴 API 密钥，终端不会显示粘贴的内容。如果设置了 `VLA_MAAS_API_KEY`，CLI 会直接读取，不再提示。登录时，CLI 调用 `GET /v1/whoami` 验证密钥，并按网关地址把密钥保存在本地。保存位置和退出登录的方法见 [robotctl](sdk/robotctl.md)。如果不想保存密钥，可以只设置环境变量，不运行登录命令。

响应里有 `robot_id` 就照原值填写。未绑定的密钥不能用来确定实体机器人的 ID；这种情况下，使用分配给本次接入的 ID，或者在服务允许测试身份时使用一个独立的测试 ID。查到身份后，还要确认哪些模型已开通。如果用的是租户密钥，也要查看状态和配额标记，才能判断是否能开启推理会话。

旧网关的 `whoami` 可能返回 404。有些网关也会返回 401，即使同一个机器人密钥能列出模型。先确认服务根地址，再设置 `VLA_MAAS_API_KEY` 并查询模型目录。如果能列出模型却查不到身份，请向接入方确认机器人 ID。如果两项都失败，见[故障排查](troubleshooting.md)。

## 3. 查询可用路由

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

从列表中复制路由 ID。展示名和模型系列名不能替代它。按[选择模型](models/catalog.md)查看该路由对你的机器人有哪些要求。下载的首次调用样例只能发给已开通权限的[匹配测试路由](tutorials/maas-101.md#choose-a-route)。列表可能为空，能列出的路由也不一定支持 `/act`。

在同一终端分别设置路由 ID 和机器人 ID：

```bash
export MAAS_MODEL='YOUR_MODEL_ROUTE_ID'
export MAAS_ROBOT_ID='YOUR_ROBOT_ID'
```

这三个 `MAAS_*` 变量供文档里的示例使用，SDK 默认不会读取。回放脚本可以使用保存的登录凭据或 `VLA_MAAS_API_KEY`。创建 `Catalog` 或 `PolicyClient` 时要显式传入密钥。`Robot` 和[机器人配置文件](sdk/robot-file.md)可以按配置读取密钥。

如果直接发 HTTP 请求或发起 WebSocket 升级，请带上这个请求头：

```http
Authorization: Api-Key YOUR_API_KEY
```

服务也接受 `Bearer`。不要把密钥写进共享文件、示例、截图或排查日志。拿到路由 ID 和机器人 ID 后，就可以[发起首次推理](tutorials/maas-101.md#choose-a-route)。
