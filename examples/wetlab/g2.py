#!/usr/bin/env python3
"""G2 WetLab HTTPS client. Python 3.9+. Only 'run' submits motion, once, after confirmation."""
import argparse
import json
import os
import re
import sys
import time
import uuid
import urllib.request
import urllib.error
from pathlib import Path
from collections import Counter

BASE = "https://baigong.shlab.org.cn/v1"
MODEL = "/wet-lab-actions/models/sagevla-a2-g2"
RUN = "/wet-lab-runs/"
SOURCES = ("joints","base_pose","curr_pose_hd","end_effector","motion_control_status")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def dump(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(path, body=None, key=None, accept="application/json"):
    token = os.environ.get("VLA_MAAS_API_KEY", "").strip()
    check(token, "Set VLA_MAAS_API_KEY in this terminal.")
    h = {"Authorization": "Api-Key " + token, "Accept": accept}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if key is not None:
        check(re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}",key), "Invalid Idempotency-Key")
        h["Idempotency-Key"] = key
    req = urllib.request.Request(BASE + path, data=data, headers=h)
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=120)


def read(path, body=None):
    with call(path,body) as r:
        return json.load(r)


def rid_path(rid):
    check(re.fullmatch(r"wlr_[A-Za-z0-9_]+", rid), "Invalid run ID")
    return RUN + rid


def plan(text):
    return read(MODEL + "/plan", {"instruction":text})["action_chunk_indices"]


def validate(lines, save=None, expected=None, robot=None, sid=None):
    first = motion = last = None
    blocks, confirmed, complete, started = [], set(), set(), set()
    counts = {}
    warnings = {}

    def advise(item):
        key=(item["robot"], item["block"], item["code"])
        if key not in warnings:
            print(f'WARNING [{key[0]} #{key[1]}] {item["message"]}',file=sys.stderr,flush=True)
        warnings[key]=item
    for raw in lines:
        if not raw.strip():
            continue
        if save:
            save.write(raw)
            save.flush()
        e = json.loads(raw)
        t = e["type"]
        if save and t not in ("sample","heartbeat"):
            dump(e)
        if t=="heartbeat":
            continue
        if t=="run.started":
            check(first is None, "Duplicate stream")
            check(not sid or e.get("workflow_session_id")==sid, "Unexpected workflow session")
            first=e
            blocks=e["action_chunk_indices"]
            check(blocks and len(blocks)==len(set(blocks)), "Invalid plan")
            check(not expected or blocks==expected, "Unexpected live plan")
            check(not robot or robot==e["embodiment"], "Unexpected robot")
        elif t.startswith("chunk.") or t=="sample":
            b=e["block"]
            check(first and e["robot"]==first["embodiment"] and b in blocks, "Unknown block")
            if t=="chunk.started":
                check(b not in started,"Duplicate block")
                started.add(b)
                counts[b]=Counter()
            check(b in started, "Missing start")
            if t=="chunk.motion_end" and e.get("confirmed") is True and e.get("status")=="succeeded":
                confirmed.add(b)
            if t=="sample":
                k=e["source"]
                check(k in SOURCES and b not in complete and counts[b][k]==e["seq"] and isinstance(e["data"],dict),"Bad sample")
                counts[b][k]+=1
                # Older saved responses have raw samples but no warning event.
                if k=="motion_control_status":
                    s=e["data"].get("status")
                    if isinstance(s,dict):
                        code,msg=s.get("error_code"),s.get("error_msg")
                        risk=isinstance(msg,str) and "collision imminent" in msg.casefold()
                        if risk or code in (2,"2"):
                            title="Collision risk reported." if risk else "Motion controller reported code 2."
                            advise(dict(robot=e["robot"],block=b,seq=e["seq"],source=k,
                                        code="collision_imminent" if risk else "motion_control_warning",
                                        error_code=code,error_msg=msg,pause_recommended=True,
                                        message=title+" Pause further commands and check safety on site immediately. "
                                                "Continue only after confirming it is safe. This warning does not stop motion."))
            if t=="chunk.warning":
                advise(e)
            if t=="chunk.data_end":
                check(not e["missing"] and all(counts[b][k]>0 for k in SOURCES) and dict(counts[b])==e["counts"], "Missing raw data")
                complete.add(b)
        elif t=="motion.end":
            motion=e
        elif t=="stream.end":
            last=e
            break
    check(first and last and motion,"Incomplete stream. Check status and replay by run ID.")
    check(last["status"]==motion["status"]=="finished",motion.get("error") or "Motion failed")
    check(not last["pending"] and confirmed==complete==set(blocks),"Incomplete confirmation or data")
    if first.get("workflow_session_id"):
        check(last.get("workflow_session_id")==first["workflow_session_id"] and
              last.get("workflow_s3_path") and last["workflow_s3_path"]==first.get("workflow_s3_path") and
              last.get("workflow_manifest_uri")==last["workflow_s3_path"]+"meta/info.json",
              "Workflow path or ID mismatch")
        check(last.get("workflow_status") in ("collecting","uploading","publishing","ready"),
              "Workflow failed. Stop and check the session.")
    for warning in last.get("warnings", []):
        advise(warning)
    advice = {"warnings":list(warnings.values()), "pause_recommended":True} if warnings else {}
    return {**advice, **{k:v for k,v in last.items() if k.startswith("workflow_")}, "run_id":first["run_id"],"blocks":blocks,"status":"finished","counts":counts,
            "s3_path":last.get("s3_path"),"manifest_uri":last.get("manifest_uri"),"uploads":last.get("uploads")}


def stream(path, body=None, key=None, expected=None):
    dest=Path("records")
    dest.mkdir(exist_ok=True)
    stem=uuid.uuid4().hex
    log=dest/(stem+".request.json")
    out=dest/(stem+".ndjson")
    log.write_text(json.dumps(dict(path=path,body=body,idempotency_key=key),ensure_ascii=False,indent=2),encoding="utf-8")
    print("Saving",out,flush=True)
    with out.open("xb") as f, call(path,body,key,"application/x-ndjson") as response:
        print("HTTP",response.status,"X-Run-Id",response.headers.get("X-Run-Id"),flush=True)
        result=validate(response,f,expected,(body or {}).get("embodiment"),(body or {}).get("workflow_session_id"))
    dump(result)


def index(ids):
    records=[]
    for rid in ids:
        base=rid_path(rid)
        state=read(base)
        expected=set()
        uploaded={}
        with call(base+"/events?follow=false&limit=1000",accept="text/event-stream") as r:
            for line in r:
                if not line.startswith(b"data:"):
                    continue
                e=json.loads(line[5:].strip())
                b=e.get("data",{})
                node=e.get("node_id")
                kind=e.get("kind")
                if kind=="recording.started" and b.get("ok") and node:
                    expected.add(node)
                if kind=="recording.finished" and b.get("status")=="succeeded" and b.get("dataset_uri"):
                    uploaded[node]={"block":b.get("block"),"dataset_uri":b["dataset_uri"]}
                if kind in ("recording.failed","recording.stop_failed"):
                    raise ValueError("Recording failure for "+rid)
        check(state["status"] not in ("failed","cancelled"),"Run did not succeed: "+rid)
        records.append(dict(run_id=rid,status=state["status"],s3_path=state.get("s3_path"),
                            manifest_uri=state.get("manifest_uri"),datasets=list(uploaded.values()),
                            upload_reports_complete=bool(expected) and expected==set(uploaded) and state["status"]=="finished"))
    return records


def workflow_id(value):
    val=uuid.UUID(value)
    check(val.version==4 and str(val)==value, "Expected canonical lowercase UUIDv4")
    return value


def workflow(sid, wait):
    deadline=time.monotonic()+wait
    while True:
        data=read(MODEL+"/workflow-sessions/"+workflow_id(sid))
        check(data["workflow_session_id"]==sid, "Workflow ID mismatch")
        status=data["workflow_status"]
        if status=="ready":
            expected=set(range(3,18))|{19,20,21,22,23,25}
            check(len(data["requests"])==11 and len(set(data["datasets"]))==21 and
                  set(data["completed_blocks"])==expected and not data["missing_uploads"] and
                  {r["block"] for r in data["recordings"]}==expected and
                  [r["dataset_uri"] for r in data["recordings"]]==data["datasets"] and
                  data["workflow_manifest_uri"]==data["workflow_s3_path"]+"meta/info.json",
                  "Invalid unified manifest")
            dump(data)
            return
        if status=="failed" or time.monotonic()>=deadline:
            dump(data)
            sys.exit(1 if status=="failed" else 2)
        time.sleep(3)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="command",required=True)
    for name in ("catalog","runners","plan","run","status","replay","check","index","new-session","workflow"):
        p=commands.add_parser(name)
        if name in ("plan","run"):
            p.add_argument("instruction")
        if name=="run":
            p.add_argument("--robot",required=True,choices=["g202","g203"])
            p.add_argument("--session",type=workflow_id,help="Optional explicit UUIDv4 for all 11 requests. Otherwise start with Open the fridge door.")
            p.add_argument("--key",help="Idempotency-Key. New requests default to a fresh UUID.")
        if name in ("status","replay"):
            p.add_argument("run_id")
        if name=="check":
            p.add_argument("file")
        if name=="workflow":
            p.add_argument("session",type=workflow_id)
            p.add_argument("--wait",type=int,default=0)
        if name=="index":
            p.add_argument("run_ids",nargs="+")
            p.add_argument("--wait",type=int,default=0,help="Wait for upload reports up to this many seconds")
    args=parser.parse_args()
    c=args.command
    if c=="new-session":
        print(uuid.uuid4())
    elif c=="workflow":
        workflow(args.session,args.wait)
    elif c=="catalog":
        dump(read(MODEL)["catalog"])
    elif c=="runners":
        dump(read("/wet-lab-workflows/runners"))
    elif c=="check":
        with open(args.file,"rb") as f:
            dump(validate(f))
    elif c=="status":
        dump(read(rid_path(args.run_id)))
    elif c=="replay":
        stream(rid_path(args.run_id)+"/trajectory")
    elif c=="index":
        deadline=time.monotonic()+args.wait
        while True:
            data=index(list(dict.fromkeys(args.run_ids)))
            if all(r["upload_reports_complete"] for r in data) or time.monotonic()>=deadline:
                dump(data)
                if not all(r["upload_reports_complete"] for r in data):
                    sys.exit(2)
                break
            time.sleep(3)
    elif c=="plan":
        dump({"action_chunk_indices":plan(args.instruction)})
    elif c=="run":
        indices=plan(args.instruction)
        card=read(MODEL)
        catalog=card["catalog"]
        check(any(r["action_chunk_indices"]==indices and r["embodiment"]==args.robot for r in catalog),
              "Wrong robot for this plan")
        key=args.key if args.key is not None else str(uuid.uuid4())
        body=dict(instruction=args.instruction,embodiment=args.robot)
        if args.session:
            check(indices in card.get("workflow_steps",[]), "Unsupported workflow step or server version")
            body["workflow_session_id"]=args.session
        dump(dict(body=body,blocks=indices,idempotency_key=key))
        print("REAL MOTION. Verify start pose, clearance and on-site emergency stop.")
        check(input("To submit this single request, type RUN "+args.robot+": ").strip()=="RUN "+args.robot,"Cancelled")
        stream(MODEL+"/runs",body,key,indices)


if __name__=="__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        print("HTTP",e.code,e.read(1000).decode("utf8","replace"),file=sys.stderr)
        sys.exit(1)
    except (ValueError,KeyError,TypeError,OSError,EOFError,KeyboardInterrupt) as e:
        print("Stopped:",str(e),"\nDo not resubmit motion blindly. Check run status first.",file=sys.stderr)
        sys.exit(1)
