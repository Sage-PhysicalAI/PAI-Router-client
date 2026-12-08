"""CPU coverage of sequential SDK lease reuse; no vendor connection or keeper process."""
from types import SimpleNamespace

from vla_maas_robot.drivers.quanta import sdk


def test_sequential_pose_joint_pose_sessions_reuse_keeper_identity(monkeypatch, tmp_path):
    calls, keepers = [], {}

    class FakeSDK:
        def __init__(self, *args):
            pass

        def message(self, name, **fields):
            return fields

        def call(self, service, method, output, request=None, timeout=None):
            calls.append((service, method, request))
            return SimpleNamespace(success=True, is_success=True, error_code=0)

        def close(self):
            pass

    def keep(client_id, path, address, descriptor):
        assert path not in keepers or keepers[path]["client_id"] == client_id
        keepers[path] = {"client_id": client_id}

    monkeypatch.setattr(sdk, "SDK", FakeSDK)
    monkeypatch.setattr(sdk, "keeper_state", keepers.get)
    monkeypatch.setattr(sdk, "ensure_keeper", keep)
    path = tmp_path / "shared-heartbeat.json"
    identities = []
    for mode in (0, 1, 0):
        session = sdk.Session("127.0.0.1:50051", None, path, control_mode=mode).open()
        try:
            identities.append(session.client_id)
        finally:
            session.close(keep_enabled=True)
    assert len(set(identities)) == 1
    assert [request["mode"] for _, method, request in calls
            if method == "SetManipulatorControlMode"] == [0, 1, 0]
    assert {method for _, method, _ in calls} == {
        "HeartBeat", "SetWorkMode", "SetManipulatorControlMode",
    }
