---
title: "Prepare camera images"
description: "Map camera roles, RGB encoding, image sizes, and preprocessing to your model contract."
---

Assign each camera a role based on its viewpoint. Keep those assignments stable when reconnecting hardware: a device may change from camera 0 to camera 1, but `wrist_left` must still be the camera on the left arm.

Use `front` for the main scene camera, `wrist` for a single arm's wrist, and `wrist_left` and `wrist_right` for a pair of wrists. A wrist-only route needs only its specified wrist. For a separate overhead or side view you can use a custom role such as `top` or `side_2`. Each custom name must match `^[a-z][a-z0-9_]{0,31}$`.

Set the same roles on the robot card and in the robot YAML. For example, the Quanta driver maps its SDK stream names to the following roles.

```yaml
cameras:
  front: {kind: quanta, stream: head}
  wrist_left: {kind: quanta, stream: left_wrist}
  wrist_right: {kind: quanta, stream: right_wrist}
```

The gateway maps `front` to the model's native field via `adapter.images.front`. The transport size comes from `io.images.front.size`.

Supply each role in `server.requires.images`. Fixed dimensions use `[height, width]`. If every role requests `any`, the client preserves each camera's resolution. Each raw or JPEG frame must fit within 1,166,400 pixels. A 1280 × 720 frame fits, while a 1920 × 1080 frame needs resizing before submission. Upgrade the client and gateway before using `any`.

## Negotiate camera roles

Declare every available camera role in `RobotHello.images`. Each role in `server.requires.images` must be present, in any order. For example, `front, wrist, top` can serve a route that requests `front, wrist`. A robot offering `front, wrist_left, wrist_right` still lacks `wrist`. Never duplicate a camera to fill a missing view.

The [Robot API](../sdk/robot.md) and `PolicyClient.request()` send only the images and image history the selected route requests. For non-camera measurements, use [named sensors](sensors.md).

## Prepare RGB frames

A raw image is a NumPy `uint8` array with shape `[H, W, 3]`. Convert a capture library's BGR output to RGB before sending. Do not send a batched tensor, channel-first layout, floating-point normalized image, or a file path in place of pixels.

For a contract using letterboxing, the protocol helper preserves aspect ratio and adds black padding:

```python
from vla_maas_protocol import resize_with_pad

images = {}
for role, size in server.requires.images.items():
    images[role] = rgb_frames[role] if size == "any" else resize_with_pad(rgb_frames[role], *size)
```

Supply `rgb_frames` as a mapping from roles to images. Get the training crop and viewpoint from your integration contact; the handshake only supplies dimensions. With the high-level client, `crop: [height, width]` in the [robot file](../sdk/robot-file.md) applies a center crop before the adapter resizes with padding. If the route expects different preprocessing, prepare the frames in your capture pipeline and confirm the resulting view matches the recorded training convention.

## Choose raw or JPEG

Raw arrays preserve pixel values exactly. JPEG may shrink uploads, but it takes time to encode and can introduce compression artifacts. Use it only if your integration supports it: `image_encodings=["raw", "jpeg"]` advertises what the client can send; it does not request a server preference. For a contract that includes `front`, replace that frame in the observation map:

```python
from vla_maas_protocol import encode_jpeg
images["front"] = encode_jpeg(images["front"], quality=90)
```

The helper requires Pillow and returns `{"enc": "jpeg", "data": ...}`. Put the JPEG bytes in `data`, never a filename or base64 text.

Capture camera frames and robot state close together. Log the age of the frames separately from request time so you can tell when images are stale. Preview the image for every role before inference. Swapped wrist cameras, reversed RGB/BGR channels, unexpected crops and stale frames can all pass a shape check. See [observations](../api/observations.md) for the full message.
