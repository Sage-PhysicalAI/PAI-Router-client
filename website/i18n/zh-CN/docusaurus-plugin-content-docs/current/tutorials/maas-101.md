---
title: "Baigong 101：第一次 API 调用"
description: "用你拿到的 Baigong endpoint 和 API key 发送一次观测，查看返回的动作。"
---

这次调用用 `PolicyClient` 向 Baigong 发送一条观测。观测由已保存的相机图像、机器人状态和一条任务指令组成。准备好服务地址、API 密钥，以及一条你有权访问且能接收这份观测的路由。推理成功时，服务会返回一个动作块，也就是一组按时间排列的动作目标。查看结果不需要机器人、GPU 或 Baigong 服务端仓库。

## 1. 安装 Client

用下载包或仓库副本，按[安装指南](../installation.md)装好 SDK。后面的命令都在同一个已激活的 Python 环境中运行。

## 2. 登录并查询路由

把示例地址换成你拿到的 HTTPS 或 WSS 服务根地址。有端口就一起填写，不用加 `/v1/models` 或 `/act` 等接口路径。

```bash
export MAAS_GATEWAY='https://YOUR_SUPPLIED_SERVICE_HOST'
robotctl login --gateway "$MAAS_GATEWAY"
robotctl whoami --gateway "$MAAS_GATEWAY" --json
robotctl models --gateway "$MAAS_GATEWAY"
```

出现提示时粘贴 API 密钥，终端不会显示粘贴的内容。如果设置了 `VLA_MAAS_API_KEY`，CLI 会直接读取。在 `whoami` 的结果中查看密钥的身份和绑定的 `robot_id`；用 `models` 列出这个密钥能看到的路由。这几步不会上传图像。如果查不到身份，见[服务访问](../access.md)中的旧网关和凭据排查方法。

## 3. 选定路由和观测 {#choose-a-route}

在同一个终端里，填入列表中的路由 ID，以及 `whoami` 返回的绑定 `robot_id`。如果密钥未绑定机器人，使用为本次接入分配的 ID，或者服务允许的测试 ID。

```bash
export MAAS_MODEL='YOUR_MODEL_ROUTE_ID'
export MAAS_ROBOT_ID='YOUR_ROBOT_ID'
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" --embodiment piper
```

下面的样例只能发给服务指定的测试路由。查看目录详情，确认目录显示 `act: true`，而且路由符合六关节 Piper 的要求：输入包含 `front` 和 `wrist` 两张 224×224 的 RGB 图像，以及 `joint_pos` 和 `gripper` 状态，不要求额外传感器；输出包含 `joint_pos` 和 `gripper` 目标。目录里的 `native.action` 如果是 `delta`，说的是底层策略的输出。标准 `/act` 响应仍然返回绝对目标。

如果你的密钥访问不了为样例指定的路由，可以向接入方索取兼容的路由，或者[用与现有路由匹配的录制观测](../examples/recorded-observation.md)。不要把这份样例发给其他路由。其他模型的要求见[兼容性检查](../models/compatibility.md)和 [`PolicyClient`](../sdk/policy-client.md)。

## 4. 发送第一次观测

把 [recorded_observation.py](pathname:///examples/recorded_observation.py) 和 [demo_observation.npz](pathname:///examples/demo_observation.npz) 下载到同一目录，然后在刚才的终端切换到该目录。NPZ 文件里是供指定测试路由使用的合成图像和状态。脚本会向你填的服务地址发送请求；有环境变量里的密钥就优先使用它，否则用已保存的登录凭据。

```bash
python recorded_observation.py --observation demo_observation.npz --instruction 'inspect the demo observation' --send
```

带 `--send` 运行时，脚本会验证身份并建立 WebSocket 会话，核对握手时确认的接口约定，然后发送一条观测。不带 `--send` 就只在本地检查文件。脚本结束时会关闭连接。

## 5. 阅读结果

收到 `actions` 后，脚本会打印会话 ID、请求耗时、目标数组的形状和第一行数值。本例中，`joint_pos` 的形状是 `[H, 6]`，`gripper` 是 `[H, 1]`；`H` 表示服务实际返回的目标数量。如果收到 `stop`，脚本会单独提示。连接或协商的能力被服务拒绝时，见[故障排查](../troubleshooting.md)。

调用成功说明服务接收了观测并返回了目标。脚本只查看这些目标，不加载驱动，也不执行动作。要试自己的数据，见[录制观测](../examples/recorded-observation.md)；要了解连接细节，见 [API 会话参考](../api/session.md)。
