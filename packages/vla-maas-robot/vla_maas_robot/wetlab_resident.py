"""Ticketed, feedback-driven capture. No motion-control methods."""
import base64
import json
from pathlib import Path
import re
import shlex
import time
import uuid
import zlib

CHANNELS = ("joints", "base_pose", "curr_pose_hd", "end_effector", "motion_control_status")


def control(m, run, rec, op):
    from .wetlab_recorder import ROBOT_ENV_LINES
    if not re.fullmatch("[A-Za-z0-9_-]+", rec.serial):
        raise ValueError("bad serial")
    if not re.fullmatch("[a-f0-9]{32}", rec.ticket):
        raise ValueError("bad capture ticket")
    opts = [m.config.remote_script, "--out", m.config.remote_out, "--serial", rec.serial, "--allow-missing"]
    if m.config.excludes:
        opts += ["--exclude", m.config.excludes]
    args = dict(op=op, argv=opts, token=rec.ticket, serial=rec.serial, out=m.config.remote_out,
                telemetry=run.telemetry, channels=CHANNELS, task=run.workflow,
                limit=int(run.max_duration_s or m.config.max_duration_s), session=rec.session)
    payload = json.dumps(args,ensure_ascii=True)
    env = "\n".join(ROBOT_ENV_LINES) + "\n" if op == "start" else ""
    return env+"python3 - <<'MCAPCTL'\nimport json\nq=json.loads("+repr(payload)+")\n"+CONTROL+"\nMCAPCTL\n"


CONTROL = r'''
from pathlib import Path
import base64,os,time,zlib,subprocess,sys
os.umask(0o077)
root=Path.home()/".local"/"state"/("wetlab-r4-"+q["serial"])
root.mkdir(parents=True,exist_ok=True,mode=0o700)
job=root/q["token"]
op=q["op"]
if op=="start":
    job.mkdir(mode=0o700)
    (job/"request").write_text(json.dumps(dict(task=q["task"],watchdog=q["limit"],deadline=time.monotonic()+50)))
    live=False
    if (root/"pid").is_file():
        try:
            pid=int((root/"pid").read_text())
            live=q["argv"][0].encode() in Path("/proc/%s/cmdline"%pid).read_bytes().split(b"\x00")
        except (ValueError,OSError):
            pass
    if not live:
        with (root/"daemon.log").open("a") as out:
            subprocess.Popen([sys.executable,"-u",q["argv"][0],"--maas-worker",str(root)]+q["argv"][1:],
                             stdout=out,stderr=out,stdin=subprocess.DEVNULL,start_new_session=True)
    (job/"ticket").write_text(q["token"])
    os.link(job/"ticket",root/"pending")
elif op=="finish":
    (job/"finish").touch()
goal={"start":"ready","finish":"sealed","wait":"complete"}[op]
deadline=time.monotonic()+{"start":55,"finish":35,"wait":240}[op]
while not (job/goal).exists():
    if (job/"failed").exists() or time.monotonic()>deadline:
        (job/"finish").touch()
        sys.exit("capture failed or timed out: "+op)
    time.sleep(.025 if op!="wait" else .15)
name=(job/"session").read_text()
if op!="start" and name!=q["session"]:
    sys.exit("mismatched recording")
if op=="finish" and q["telemetry"]:
    base=Path(q["out"])/name/"state"
    rows={k:(base/(k+".jsonl")).read_text() for k in q["channels"]}
    raw=zlib.compress(json.dumps(rows,separators=(",",":")).encode(),1)
    if len(raw)<8*1024*1024:
        print("G2_ROWS="+base64.b64encode(raw).decode())
print("G2_CAPTURE="+name)
'''


def request(m,run,rec,op):
    if op=="start":
        rec.ticket=uuid.uuid4().hex
    rc,out=m._ssh(rec,control(m,run,rec,op),dict(start=75,finish=50,wait=270)[op])
    name=next((x.strip()[11:] for x in out.splitlines() if x.startswith("G2_CAPTURE=")),None)
    if rc or not name or not re.fullmatch(r"[0-9]{8}_[0-9]{6}_"+re.escape(rec.serial),name):
        raise RuntimeError("resident capture "+op+" not confirmed: "+out[-130:].split("G2_ROWS=")[0])
    if op=="start":
        rec.session=name
        rec.status="running"
    elif rec.session!=name:
        raise RuntimeError("capture session mismatch")
    if op=="finish" and run.telemetry:
        encoded=next((x[8:] for x in out.splitlines() if x.startswith("G2_ROWS=")),None)
        if encoded:
            rows=json.loads(zlib.decompress(base64.b64decode(encoded,validate=True)))
            if set(rows)==set(CHANNELS):
                rec.early_rows=rows
    return name
