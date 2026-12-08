# SPDX-License-Identifier: MIT
"""``quanta``: the Quanta X1 Pro's head and wrist cameras, read from the SDK's typed video streams.

Reads streams the robot already publishes; never starts or reconfigures a
camera. One long-lived server stream per camera (one-shot image RPCs wait for
a ROS sample each time; ``RosBridge.SubscribeTopic`` is never used). A frame
is accepted only when its ROS stamp is new and less than ``max_age_s`` old
on both the source and the local clock. Frames are JPEG, decoded to RGB with
Pillow (or OpenCV when Pillow is missing).

The wrist cameras deliver 4:3 and the head camera 16:9; the Dream policies
saw 16:9, so the robot file center-crops the wrists (``crop: [360, 640]``).
"""

from __future__ import annotations

import io
import time

import numpy as np

from vla_maas_robot.cameras import Camera
from vla_maas_robot.drivers.quanta.sdk import SDK

STREAMS = {
    "head": ("HeadCamera", "GetRGBVideoStream"),
    "left_wrist": ("LeftArmCamera", "GetVideoStream"),
    "right_wrist": ("RightArmCamera", "GetVideoStream"),
}
FATAL = ("UNIMPLEMENTED", "INVALID_ARGUMENT", "PERMISSION_DENIED", "UNAUTHENTICATED")


def decode_jpeg(data: bytes) -> np.ndarray:
    try:
        from PIL import Image

        return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))
    except ImportError:
        import cv2

        bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("undecodable camera frame") from None
        return np.ascontiguousarray(bgr[:, :, ::-1])


class QuantaCamera(Camera):
    def __init__(
        self,
        stream: str = "head",
        sdk_address: str = "127.0.0.1:50051",
        descriptor: str | None = None,
        max_age_s: float = 0.2,
        width: int | None = None,  # informational: the stream's size is the robot's
        height: int | None = None,
        fps: float | None = None,
    ) -> None:
        super().__init__()
        if stream not in STREAMS:
            raise ValueError(f"Quanta camera stream must be one of {sorted(STREAMS)}, got {stream!r}")
        self.stream, self.max_age_s = stream, float(max_age_s)
        self.sdk_address, self.descriptor = sdk_address, descriptor
        self.sdk: SDK | None = None
        self._call = None
        self._iter = None
        self._previous: float | None = None
        self.reconnects = 0

    def open(self) -> None:
        self.sdk = SDK(self.sdk_address, self.descriptor)
        self._connect()

    def _connect(self) -> None:
        service, method = STREAMS[self.stream]
        self._call = self.sdk.stream(service, method, "sensor_msgs.CompressedImage")
        self._iter = iter(self._call)

    def grab(self) -> np.ndarray:
        failures = 0
        while not self._stop.is_set():
            try:
                message = next(self._iter)
            except StopIteration:
                message = None
            except Exception as exc:  # grpc.RpcError
                code = getattr(getattr(exc, "code", lambda: None)(), "name", "")
                if code in FATAL or self._stop.is_set():
                    raise
                message = None
            if message is None:
                failures += 1
                self.reconnects += 1
                self._call.cancel()
                time.sleep(min(1.0, 0.1 * 2 ** min(failures - 1, 4)))
                self._connect()
                continue
            failures = 0
            stamp = message.header.stamp.sec + message.header.stamp.nanosec / 1e9
            if stamp == self._previous or not -0.1 <= time.time() - stamp < self.max_age_s:
                continue  # a repeat or an old sample: wait for a fresh one
            self._previous = stamp
            return decode_jpeg(message.data)
        raise RuntimeError("camera stopped")

    def stop(self) -> None:
        self._stop.set()
        if self._call is not None:
            self._call.cancel()  # unblocks a grab waiting on the stream
        super().stop()

    def release(self) -> None:
        if self._call is not None:
            self._call.cancel()
        if self.sdk is not None:
            self.sdk.close()
