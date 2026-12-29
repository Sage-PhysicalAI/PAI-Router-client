import pytest
from vla_maas_robot.wetlab import WetLabClient,WetLabError
from vla_maas_robot.g2_result import SOURCES

def stream():
    yield dict(type="run.started",run_id="r",embodiment="g203",action_chunk_indices=[8])
    node=dict(robot="g203",block=8,node_id="door")
    yield dict(type="chunk.started",**node)
    yield dict(type="chunk.motion_end",confirmed=True,status="succeeded",**node)
    yield dict(type="motion.end",status="finished")
    for s in SOURCES:
        yield dict(type="sample",seq=0,source=s,data=dict(wall_time=2),**node)
    yield dict(type="chunk.data_end",counts=dict.fromkeys(SOURCES,1),missing=[],**node)
    yield dict(type="stream.end",status="finished",pending=[],uploads={"door":"pending"})

def test_blocking_sdk(monkeypatch):
    client=WetLabClient("http://unused")
    monkeypatch.setattr(client,"g2_execute",lambda *_:stream())
    r=client.act(instruction="Close the fridge door",embodiment="g203")
    assert r.status=="finished" and r.uploads["door"]=="pending"
    assert r.trajectory["g203"]["8"]["joints"]==[{"wall_time":2}]
    with pytest.raises(ValueError):
        client.act(model="wrong",instruction="Close the fridge door",embodiment="g203")

@pytest.mark.parametrize("drop",["chunk.motion_end","motion.end","chunk.data_end","stream.end","sample"])
def test_incomplete_no_resubmit(monkeypatch,drop):
    client=WetLabClient("http://unused")
    calls=[]
    def submit(*args):
        calls.append(args)
        return (ev for ev in stream() if ev["type"]!=drop)
    monkeypatch.setattr(client,"g2_execute",submit)
    with pytest.raises(WetLabError) as exc:
        client.act(instruction="Close the fridge door",embodiment="g203")
    assert exc.value.body["run_id"]=="r" and len(calls)==1


def test_workflow_session(monkeypatch):
    client = WetLabClient("http://unused")
    sid = "bca35011-c420-4e17-ade8-51c67265fc61"

    def fake(path, body, idempotency_key):
        assert body["workflow_session_id"] == sid and idempotency_key == "op"
        for ev in stream():
            if ev["type"] == "stream.end":
                ev.update(workflow_session_id=sid, workflow_s3_path="s3://example/w/",
                          workflow_manifest_uri="s3://example/w/meta/info.json",
                          workflow_status="collecting", workflow_uploaded_blocks=5)
            yield ev
    monkeypatch.setattr(client, "_g2_stream", fake)
    result = client.act(instruction="Close the fridge door", embodiment="g203",
                        idempotency_key="op", workflow_session_id=sid)
    assert result.workflow_status == "collecting" and result.workflow_uploaded_blocks == 5
    assert result.workflow_manifest_uri == result.workflow_s3_path + "meta/info.json"
    monkeypatch.setattr(client, "_request", lambda method, path: (method, path))
    assert client.g2_workflow(sid) == ("GET", "/v1/wet-lab-actions/models/sagevla-a2-g2/workflow-sessions/" + sid)
    with pytest.raises(ValueError):
        client.g2_workflow("../bad")


def test_controller_advisory_is_preserved(monkeypatch):
    client = WetLabClient("http://unused")
    warning = dict(robot="g203", block=8, error_code=2, pause_recommended=True)

    def events():
        for ev in stream():
            if ev["type"] == "stream.end":
                ev.update(warnings=[warning], pause_recommended=True)
                yield dict(type="chunk.warning", **warning)
            yield ev

    monkeypatch.setattr(client, "g2_execute", lambda *_: events())
    observed = []
    result = client.act(instruction="Close the fridge door", embodiment="g203", on_event=observed.append)
    assert result.pause_recommended and result.warnings == [warning] and result.status == "finished"
    assert [e for e in observed if e["type"]=="chunk.warning"] == [dict(type="chunk.warning", **warning)]
