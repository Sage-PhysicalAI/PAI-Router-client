# SPDX-License-Identifier: MIT
"""Quanta manufacturer SDK over gRPC; nothing here changes a mode on construction.

Message types come from the SDK server's own gRPC reflection, or from a
``FileDescriptorSet`` exported from it (``descriptor``) on an SDK with
reflection turned off; no generated stubs are vendored.

SDK 1.0.2 can segfault if a client deadline cancels a unary call before its
ROS service wait completes, so a call is never cancelled: the wait for it is
bounded locally, the RPC stays alive, and the transport refuses further calls
after a local timeout (no automatic retry). Closing waits for pending calls
on a non-daemon thread for the same reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

LOCAL_ADDRESSES = ("127.0.0.1:50051", "localhost:50051")


def _grpc():
    try:
        import grpc
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    except ImportError as exc:
        raise ImportError(
            "the Quanta X1 Pro driver needs grpcio and protobuf: pip install 'vla-maas-robot[quanta]'"
        ) from exc
    return grpc, descriptor_pb2, descriptor_pool, message_factory


class SDK:
    def __init__(self, address: str = "127.0.0.1:50051", descriptor: str | None = None) -> None:
        if address not in LOCAL_ADDRESSES:
            # The deployed endpoint is local to the robot, not a public service.
            raise ValueError(f"the Quanta SDK is served on the robot itself ({LOCAL_ADDRESSES[0]}), got {address!r}")
        grpc, descriptor_pb2, descriptor_pool, message_factory = _grpc()
        self._grpc, self._factory = grpc, message_factory
        self.address = address
        self.channel = grpc.insecure_channel(address, options=[("grpc.max_receive_message_length", 16 << 20)])
        self._pending: set = set()
        self._pending_lock = threading.Lock()
        self._closing = False
        self._fault: str | None = None
        if descriptor:
            self.pool = descriptor_pool.DescriptorPool()
            files = list(descriptor_pb2.FileDescriptorSet.FromString(Path(descriptor).expanduser().read_bytes()).file)
            while files:  # add in dependency order
                added = [f for f in files if self._try_add(f)]
                if not added:
                    raise ValueError(f"descriptor {descriptor}: missing dependencies of {[f.name for f in files]}")
                files = [f for f in files if f not in added]
        else:
            try:
                from grpc_reflection.v1alpha.proto_reflection_descriptor_database import (
                    ProtoReflectionDescriptorDatabase,
                )
            except ImportError as exc:
                raise ImportError(
                    "reading the Quanta SDK's message types needs grpcio-reflection "
                    "(pip install 'vla-maas-robot[quanta]'), or set descriptor: to an exported FileDescriptorSet"
                ) from exc
            self.pool = descriptor_pool.DescriptorPool(ProtoReflectionDescriptorDatabase(self.channel))

    def _try_add(self, file) -> bool:
        try:
            self.pool.Add(file)
            return True
        except (TypeError, ValueError):
            return False

    def message(self, name: str, **fields):
        return self._factory.GetMessageClass(self.pool.FindMessageTypeByName(name))(**fields)

    def call(self, service: str, method: str, output: str, request=None, timeout: float = 2.0):
        request = request if request is not None else self.message("google.protobuf.Empty")
        reply_type = type(self.message(output))
        if self._closing or self._fault:
            raise RuntimeError(self._fault or "the Quanta SDK connection is closing")
        future = self.channel.unary_unary(
            f"/xr.sdk.{service}/{method}",
            request_serializer=type(request).SerializeToString,
            response_deserializer=reply_type.FromString,
        ).future(request)
        with self._pending_lock:
            self._pending.add(future)
        future.add_done_callback(self._finished)
        try:
            return future.result(timeout=timeout)
        except self._grpc.FutureTimeoutError:
            self._fault = (
                f"SDK {service}.{method} took longer than {timeout}s; the call is kept open (cancelling it can crash "
                "SDK 1.0.2) and this connection takes no further calls"
            )
            raise TimeoutError(self._fault) from None

    def _finished(self, future) -> None:
        with self._pending_lock:
            self._pending.discard(future)

    def execute(self, service: str, method: str, request, timeout: float = 0.5) -> None:
        result = self.call(service, method, "xr.sdk.ExecutionResult", request, timeout)
        if not result.is_success or result.error_code != 0:
            raise RuntimeError(f"SDK refused {service}.{method}: {result.error_code} {result.error_message}")

    def stream(self, service: str, method: str, output: str):
        """A server stream of ``output`` messages (the camera RPCs); the caller cancels it."""
        empty = self.message("google.protobuf.Empty")
        return self.channel.unary_stream(
            f"/xr.sdk.{service}/{method}",
            request_serializer=type(empty).SerializeToString,
            response_deserializer=type(self.message(output)).FromString,
        )(empty)

    def close(self) -> None:
        with self._pending_lock:
            if self._closing:
                return
            self._closing = True
            pending = list(self._pending)
        if not pending:
            self.channel.close()
            return

        def drain() -> None:
            for future in pending:
                try:
                    future.result()
                except Exception:  # noqa: BLE001 - only waiting for it to end
                    pass
            self.channel.close()

        # Non-daemon: an ordinary exit must not cancel a retained call by ending the process under it.
        threading.Thread(target=drain, name="quanta-sdk-drain", daemon=False).start()


class Session:
    """SDK client ownership: a heartbeat every 0.25 s, SDK work mode 3 and selected control mode.

    Opened only for motion. ``close(keep_enabled=True)`` hands the heartbeat to
    a detached keeper process (:func:`ensure_keeper`) before stopping its own,
    so the arms stay enabled and hold after this process exits.
    """

    def __init__(self, address: str, descriptor: str | None, state_path: Path, control_mode: int = 1) -> None:
        if control_mode not in (0, 1):
            raise ValueError("Quanta control_mode must be 0 (end pose) or 1 (joint position)")
        self.sdk = SDK(address, descriptor)
        self.address, self.descriptor, self.state_path = address, descriptor, state_path
        self.control_mode = control_mode
        keeper = keeper_state(state_path)
        self.client_id = keeper["client_id"] if keeper else "maas-quanta-" + uuid.uuid4().hex
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: BaseException | None = None

    def _beat(self) -> None:
        reply = self.sdk.call(
            "State", "HeartBeat", "xr.sdk.HeartBeatResponse",
            self.sdk.message("xr.sdk.HeartBeatRequest", client_id=self.client_id), timeout=1.0,
        )
        if not reply.success:
            raise RuntimeError("the Quanta SDK refused the heartbeat")

    def open(self) -> Session:
        try:
            self._beat()
            self._thread = threading.Thread(target=self._run, name="quanta-sdk-heartbeat", daemon=True)
            self._thread.start()
            self._mode("System", "SetWorkMode", "xr.sdk.RobotModeParam", 3, "SDK work mode 3")
            self._mode(
                "RobotControl", "SetManipulatorControlMode", "xr.sdk.ManipulatorControlModeParam",
                self.control_mode, "end-pose control mode" if self.control_mode == 0 else "joint-position control mode",
            )
            self.check()
            return self
        except BaseException:
            self.close()
            raise

    def _mode(self, service: str, method: str, param: str, mode: int, what: str) -> None:
        result = self.sdk.call(service, method, "xr.sdk.ExecutionResult", self.sdk.message(param, mode=mode), timeout=10)
        if not result.is_success or result.error_code:
            raise RuntimeError(f"SDK refused {what}: {result.error_code} {result.error_message}")

    def _run(self) -> None:
        while not self._stop.wait(0.25):
            try:
                self._beat()
            except BaseException as exc:  # noqa: BLE001 - surfaced by check()
                self.error = exc
                return

    def check(self) -> None:
        if self.error is not None:
            raise RuntimeError(f"Quanta SDK heartbeat failed: {self.error}")

    def close(self, keep_enabled: bool = False) -> None:
        try:
            if keep_enabled and self.error is None:
                ensure_keeper(self.client_id, self.state_path, self.address, self.descriptor)
        finally:
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=2)
            self.sdk.close()


# -- exit keeper: the heartbeat after this process exits ----------------------------


def keeper_state(path: Path) -> dict | None:
    """The live keeper's state (``pid``, ``client_id``), or None when none is beating."""
    try:
        state = json.loads(path.read_text())
        cmdline = Path(f"/proc/{state['pid']}/cmdline").read_bytes().split(b"\0")
        if b"vla_maas_robot.drivers.quanta.sdk" not in cmdline:
            return None
        if not 0 <= time.time() - float(state["updated"]) < 3:
            return None
        return state
    except (OSError, ValueError, KeyError, TypeError):
        return None


def ensure_keeper(client_id: str, path: Path, address: str, descriptor: str | None) -> None:
    state = keeper_state(path)
    if state is not None:
        if state["client_id"] != client_id:
            raise RuntimeError("the Quanta exit heartbeat belongs to another SDK client")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, "-m", "vla_maas_robot.drivers.quanta.sdk", client_id, str(path), address]
    if descriptor:
        args.append(descriptor)
    with path.with_suffix(".log").open("a") as log:
        process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, start_new_session=True, text=True
        )
    import select

    ready, _, _ = select.select([process.stdout], [], [], 4)
    if not ready or process.stdout.readline().strip() != "READY":
        process.terminate()
        process.wait(timeout=3)
        raise RuntimeError(f"could not hand the SDK heartbeat to the exit keeper; see {path.with_suffix('.log')}")
    process.stdout.close()


def stop_keeper(path: Path) -> bool:
    """Ends a live keeper; the SDK then drops the lease (vendor behaviour on a lost heartbeat)."""
    state = keeper_state(path)
    if state is None:
        return False
    os.kill(int(state["pid"]), 15)
    return True


def _keeper_main(client_id: str, path: str, address: str, descriptor: str | None = None) -> None:
    """Beats for ``client_id`` until killed or refused; writes no robot target."""
    sdk = SDK(address, descriptor)
    state_path = Path(path)
    first = True
    try:
        while True:
            reply = sdk.call(
                "State", "HeartBeat", "xr.sdk.HeartBeatResponse",
                sdk.message("xr.sdk.HeartBeatRequest", client_id=client_id), timeout=1.0,
            )
            if not reply.success:
                raise RuntimeError("the Quanta SDK refused the exit heartbeat")
            tmp = state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"pid": os.getpid(), "client_id": client_id, "updated": time.time()}))
            tmp.chmod(0o600)
            tmp.replace(state_path)
            if first:
                print("READY", flush=True)
                sys.stdout.close()
                first = False
            time.sleep(0.25)
    finally:
        sdk.close()


if __name__ == "__main__":
    _keeper_main(*sys.argv[1:])
