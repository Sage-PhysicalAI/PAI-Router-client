import base64
import json
import threading
import zlib
from vla_maas_robot.wetlab_recorder import RecorderConfig, RecorderManager, RunRecording, RobotRecording
from vla_maas_robot.wetlab_resident import CHANNELS,request
from vla_maas_robot.wetlab import WetLabClient
import pytest


def test_early_delivery_before_video_copy(tmp_path):
    name="20261225_171100_G2"
    ready=threading.Event()
    sent=[]
    state={k:'{"wall_time": 32.500}\n' for k in CHANNELS}
    raw=base64.b64encode(zlib.compress(json.dumps(state).encode())).decode()
    def ssh(r,script,t):
        assert "kill -INT" not in script
        return 0,"G2_ROWS="+raw+"\r\nG2_CAPTURE="+name+"\r\n"
    def report(url,api,data,timeout):
        sent.extend(data["rows"])
        ready.set()
        return 200,""
    r=RobotRecording("g202","local","","",22,"G2")
    run=RunRecording("wlr_demo_node","test","",None,60,{"g202":r},parent_run_id="wlr_demo",
                     node_id="node",telemetry=True)
    manager=RecorderManager("https://local","",{},RecorderConfig(enabled=True,resident=True,
                               local_root=str(tmp_path)),ssh_fn=ssh,report_fn=report)
    request(manager,run,r,"start")
    run.start_done.set()
    manager._runs[run.run_id]=run
    manager._start_finalize=lambda run:None  # No full copy, no S3.
    assert manager.finish({"run_id":run.run_id})["ok"]
    assert ready.wait(2)
    assert sorted(sent)==sorted([[k,v.strip()] for k,v in state.items()])
    assert r.local_session is None
    r.session="another"
    with pytest.raises(RuntimeError,match="mismatch"):
        request(manager,run,r,"finish")


def test_sdk_idempotent_submissions(monkeypatch):
    c=WetLabClient("https://example.invalid","test")
    seen=[]
    class Stop(Exception):pass
    class Capture:
        def open(self,req,timeout):
            seen.append(req.get_header("Idempotency-key"))
            raise Stop
    monkeypatch.setattr(c,"_opener",lambda:Capture())
    with pytest.raises(Stop):
        c.act(instruction="Open the fridge door", embodiment="g203",idempotency_key="logical-1")
    with pytest.raises(Stop):
        c.run_action(runner="edge",blocks=[3],idempotency_key="logical-2")
    with pytest.raises(Stop):
        c.create_run("full_flow_no_signal",idempotency_key="logical-3")
    assert seen==["logical-1","logical-2","logical-3"]
