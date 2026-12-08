---
title: "准备相机图像"
description: "根据模型契约配置相机角色、RGB 编码、图像尺寸和预处理。"
---

按视角给每台相机分配角色，重连设备后也要保持角色和视角一致。例如，camera 0 重连后可能变成 camera 1，但 `wrist_left` 始终对应左臂上的相机。

标准角色为 `front`、`top`、`left`、`right`、`wrist`、`wrist_left` 和 `wrist_right`。`side_2` 或 `belly` 等自定义角色必须匹配 `^[a-z][a-z0-9_]{0,31}$`：以小写字母开头，后接最多 31 个小写字母、数字或下划线。只有模型契约包含自定义角色时，模型才会使用它。

为 `server.requires.images` 列出的每个角色发送图像，尺寸按对应的 `[height, width]` 设置。要求因路由和机器人形态而异。能否使用自定义相机，以网关返回的契约为准；升级 SDK 不会给现有模型增加相机输入。

## 协商相机角色

在 `RobotHello.images` 中声明机器人实际配备的相机。握手时，当前的 `PolicyClient.connect()` 会发送标准角色和 `server.requires.images` 要求的自定义角色。客户端会省略未请求的自定义角色，因此即使机器人有额外的相机，也能连接旧版网关。高层 [Robot API](../sdk/robot.md) 也只发送当前会话请求的图像。

自行实现协议时，请在发送 `robot_hello` 前执行相同的筛选：旧版网关会拒绝不认识的相机角色。自定义角色是相机标识符，不会添加新的机器人状态字段。非相机测量请使用[具名传感器](sensors.md)。

## 准备 RGB 帧

原始图像是形状为 `[H, W, 3]` 的 NumPy `uint8` 数组。发送前，请将采集库的 BGR 输出转换为 RGB。不要用批量张量、通道在前的布局、浮点归一化图像或文件路径来代替像素数据。

如果契约要求等比缩放并填充，用下面的协议辅助函数保留宽高比，再用黑边补足尺寸：

```python
from vla_maas_protocol import resize_with_pad

images = {}
for role, (height, width) in server.requires.images.items():
    images[role] = resize_with_pad(rgb_frames[role], height, width)
```

应用按角色把图像放入 `rgb_frames`。握手只给出尺寸，训练时用的裁剪方式和视角需要向集成联系人确认。使用高层客户端时，可在[机器人配置文件](../sdk/robot-file.md)中设置 `crop: [height, width]`，先做中心裁剪，再由适配器等比缩放并填充。如果路由需要其他预处理，请在采集流程中处理图像，并确认最终视图符合训练数据的采集约定。

## 选择原始数组或 JPEG

原始数组会保留每个像素的原值。JPEG 可能减少上传的数据量，但需要编码时间，也可能带来压缩失真。先确认集成支持 JPEG，再使用这种格式。`image_encodings=["raw", "jpeg"]` 声明客户端能发送的格式，不要求服务端选择偏好的格式。如果契约包含 `front`，可以直接替换观测里的这帧图像：

```python
from vla_maas_protocol import encode_jpeg
images["front"] = encode_jpeg(images["front"], quality=90)
```

这个函数需要 Pillow，返回 `{"enc": "jpeg", "data": ...}`。`data` 放的是 JPEG 字节，不能填文件名或 base64 文本。

尽量在相近时刻采集相机图像和机器人状态。把帧从采集至今的时间与请求耗时分开记录，免得把过期图像当成新数据。推理前预览每个角色的图像。腕部相机角色对调、RGB/BGR 顺序弄反、裁剪不对或图像过期时，数组形状仍可能正确。完整消息请参阅[观测](../api/observations.md)。
