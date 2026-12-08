---
title: "Prepare camera images"
description: "Map camera roles, RGB encoding, image sizes, and preprocessing to your model contract."
---

Assign each camera a role based on its viewpoint. Keep those assignments stable when reconnecting hardware: a device may change from camera 0 to camera 1, but `wrist_left` must still be the camera on the left arm.

Standard roles are `front`, `top`, `left`, `right`, `wrist`, `wrist_left`, and `wrist_right`. Custom roles, such as `side_2` or `belly`, must match `^[a-z][a-z0-9_]{0,31}$`: a lowercase letter followed by up to 31 lowercase letters, digits, or underscores. A model uses a custom role only when its contract includes it.

Send an image for every role in `server.requires.images` at the requested `[height, width]`. Requirements vary by route and embodiment. Check custom-camera support against the contract from your assigned gateway; installing a newer SDK does not add camera inputs to an existing model.

## Negotiate camera roles

Declare the cameras your robot actually has in `RobotHello.images`. The current `PolicyClient.connect()` offers standard roles and the custom roles requested by `server.requires.images`. The client leaves unrequested custom roles out of the handshake so robots with extra cameras can connect to older gateways. The high-level [Robot API](../sdk/robot.md) also sends only the images requested by the session.

When implementing the protocol yourself, apply the same filtering before sending `robot_hello`: older gateways reject unfamiliar camera roles. Custom roles are camera identifiers; they do not add new robot state fields. For non-camera measurements, use [named sensors](sensors.md).

## Prepare RGB frames

A raw image is a NumPy `uint8` array with shape `[H, W, 3]`. Convert a capture library's BGR output to RGB before sending. Do not send a batched tensor, channel-first layout, floating-point normalized image, or a file path in place of pixels.

For a contract using letterboxing, the protocol helper preserves aspect ratio and adds black padding:

```python
from vla_maas_protocol import resize_with_pad

images = {}
for role, (height, width) in server.requires.images.items():
    images[role] = resize_with_pad(rgb_frames[role], height, width)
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
