"""No live robots, storage writes or credentials required."""
import io
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest
from vla_maas_robot.wetlab_archive import unpack
from vla_maas_robot.wetlab_receipt import tree_digest
from vla_maas_robot.wetlab_recorder import RecorderConfig, RecorderManager, RobotRecording, RunRecording

SERIAL = "G2EXAMPLE00202"
SESSION = "20261225_165916_" + SERIAL
TICKET = "f" * 32


@pytest.mark.parametrize("member", ["../escape", "/absolute", "other/session.json",
                                    SESSION + "/../escape", SESSION + "/link"])
def test_bad_tar(tmp_path, member):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        item = tarfile.TarInfo(member)
        if member.endswith("link"):
            item.type = tarfile.SYMTYPE
            item.linkname = ".."
        tar.addfile(item)
    buf.seek(0)
    with pytest.raises(ValueError, match="unsafe"):
        unpack(buf, tmp_path, SESSION)


def test_link_rejected(tmp_path):
    (tmp_path / "link").symlink_to("somewhere")
    with pytest.raises(ValueError):
        tree_digest(tmp_path)


@pytest.mark.parametrize("case", ["ok", "old", "wrong_id", "upload", "report", "duplicate",
                                  "wrong_ack", "telemetry", "forced_stop", "sha", "dataset", "changed", "other_robot"])
def test_cleanup_barriers(tmp_path, case, monkeypatch):
    raw = tmp_path / SESSION
    raw.mkdir()
    metadata = dict(serial=SERIAL)
    if case != "old":
        metadata["maas_capture_id"] = "a" * 32 if case == "wrong_id" else TICKET
    (raw / "session.json").write_text(json.dumps(metadata))
    rec = RobotRecording("g202", "local", "user", "", 22, SERIAL, session=SESSION, capture_id=TICKET,
                         status="copied", local_session=str(raw), stopped_cleanly=case != "forced_stop")
    run = RunRecording("wlr_1_n", "wf", "", "s3://example/wlr_1_n", 5, {"g202": rec},
                       parent_run_id="wlr_1", node_id="n", telemetry=True)
    cfg = RecorderConfig(enabled=True, cleanup_verified=True, archive_transfer=True, local_root=str(tmp_path),
                         uploader=__file__, converter=__file__, report_retries=1)
    received = []

    def ssh(robot, script, timeout):
        # Run the exact remote guard on a disposable local fixture, never /data.
        code = script.split("\n", 1)[1].split("\nMAAS_RECEIPT")[0]
        assert 'Path("/data/recordings")' in code
        code = code.replace('Path("/data/recordings")', "Path(" + repr(str(tmp_path)) + ")")
        if case == "changed":
            (raw / "late").write_text("late")
        if case == "other_robot":
            code = code.replace("remove_verified('g202'", "remove_verified('g203'")
        try:
            exec(code, {"__name__": "test_guard"})
        except ValueError:
            return 1, "refused"
        return 0, "MAAS_CLEANED=" + SESSION

    def report(url, api_key, body, timeout):
        received.append(dict(body))
        if case == "report":
            return 403, ""
        return 202, json.dumps(dict(accepted=True, duplicate=case == "duplicate", run_id="wlr_1",
                                    robot="g203" if case == "wrong_ack" else "g202", kind="recording.finished"))

    def upload(path, uri):
        if case == "upload":
            raise ValueError("failed")
        return dict(dataset_uri=uri, files=11, sha256_verified=0 if case == "sha" else 11,
                    data_parquets=["data/a.parquet"])
    m = RecorderManager("", "", {}, cfg, ssh_fn=ssh, report_fn=report)
    d = tmp_path / run.run_id / "lerobot_v3" / "g202" / "meta"
    d.mkdir(parents=True)
    manifest = dict(run_id=run.run_id, robot=rec.robot, robot_serial=rec.serial, n_frames=5,
                    source_session="other" if case == "dataset" else SESSION)
    (d / "recording_manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(m, "_upload", upload)
    monkeypatch.setattr(m, "_send_trajectory", lambda *_: case != "telemetry")
    old = tmp_path / ("20261224_165916_" + SERIAL)
    old.mkdir()
    m._finalize_robot(run, rec)
    assert received and old.exists()
    assert raw.exists() == (case != "ok")
    result = json.loads((tmp_path / run.run_id / "result_g202.json").read_text())
    assert (result["robot_cleanup"] == "removed") == (case == "ok")


def test_default_and_new_receipt(monkeypatch):
    monkeypatch.delenv("MAAS_WETLAB_RECORDER_CLEANUP_VERIFIED", raising=False)
    assert not RecorderConfig.from_env().cleanup_verified
    monkeypatch.setenv("MAAS_WETLAB_RECORDER_CLEANUP_VERIFIED", "1")
    m = RecorderManager("", "", {}, RecorderConfig.from_env())
    r = RobotRecording("g202", "local", "user", "", 22, SERIAL, capture_id=TICKET)
    script = m._start_script(r, SimpleNamespace(workflow="wf", max_duration_s=3, node_id="n"))
    assert "export MAAS_CAPTURE_ID=" + TICKET in script
