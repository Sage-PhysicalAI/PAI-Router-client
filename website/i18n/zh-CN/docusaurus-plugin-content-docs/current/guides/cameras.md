---
title: "准备相机图像"
description: "根据模型契约配置相机角色、RGB 编码、图像尺寸和预处理。"
---

按视角给每台相机分配角色，重连设备后也要保持角色和视角一致。例如，camera 0 重连后可能变成 camera 1，但 `wrist_left` 始终对应左臂上的相机。

主视角用 `front`，单臂腕部用 `wrist`，双臂左腕和右腕分别用 `wrist_left`、`wrist_right`。只要求腕部视角的模型可以仅配对应腕部相机。独立的额外俯视或侧视相机可以使用 `top`、`side_2` 等自定义角色，名称需匹配 `^[a-z][a-z0-9_]{0,31}$`。

机型卡和机器人 YAML 要使用相同的角色。以量子机器人的配置为例，`stream` 保留厂商 SDK 的视频流名称。

```yaml
cameras:
  front: {kind: quanta, stream: head}
  wrist_left: {kind: quanta, stream: left_wrist}
  wrist_right: {kind: quanta, stream: right_wrist}
```

模型卡的 `io.images.front.size` 决定传输尺寸，网关通过 `adapter.images.front` 将主视角映射到模型服务的字段。

按 `server.requires.images` 提供每个视角。固定尺寸用 `[高, 宽]`。如果所有视角都声明 `any`，客户端保留每台相机的分辨率。每张图像的高乘宽最多为 1,166,400 像素，原始图像和 JPEG 都受限。1280 × 720 可以直接传，1920 × 1080 需先缩小。使用 `any` 时需升级客户端和网关。

## 协商相机角色

在 `RobotHello.images` 中声明全部可用相机角色。必须包含 `server.requires.images` 要求的每个角色，顺序不限，可以多配。例如，`front, wrist, top` 满足 `front, wrist` 的要求。只有 `front, wrist_left, wrist_right` 时仍缺少 `wrist`。请勿复制同一路画面来填补缺失的视角。

[Robot API](../sdk/robot.md) 和 `PolicyClient.request()` 只发送当前路由需要的图像和历史帧。非相机测量请使用[具名传感器](sensors.md)。

## 准备 RGB 帧

原始图像是形状为 `[H, W, 3]` 的 NumPy `uint8` 数组。发送前，请将采集库的 BGR 输出转换为 RGB。不要用批量张量、通道在前的布局、浮点归一化图像或文件路径来代替像素数据。

如果契约要求等比缩放并填充，用下面的协议辅助函数保留宽高比，再用黑边补足尺寸：

```python
from vla_maas_protocol import resize_with_pad

images = {}
for role, size in server.requires.images.items():
    images[role] = rgb_frames[role] if size == "any" else resize_with_pad(rgb_frames[role], *size)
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
