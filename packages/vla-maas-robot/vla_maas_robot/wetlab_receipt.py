"""Single-session receipt check. Also executed on G2 via a Python stdin script."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat


def tree_digest(directory):
    directory = Path(directory)
    if directory.resolve(strict=True) != directory.absolute():
        raise ValueError("non-canonical session path")
    digest = hashlib.sha256()
    device = directory.stat().st_dev
    for item in sorted(directory.rglob("*")):
        info = item.lstat()
        if info.st_dev != device or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError("unexpected session entry")
        name = item.relative_to(directory).as_posix()
        if stat.S_ISDIR(info.st_mode):
            name += "/"
        digest.update(os.fsencode(name) + b"\0")
        if stat.S_ISREG(info.st_mode):
            obj = hashlib.sha256()
            with item.open("rb") as src:
                for block in iter(lambda: src.read(1024 * 1024), b""):
                    obj.update(block)
            digest.update(obj.digest())
    return digest.hexdigest()


def check_capture(directory, serial, ticket):
    if not re.fullmatch(r"[a-f0-9]{32}", ticket):
        raise ValueError("missing capture receipt")
    info = json.loads((directory / "session.json").read_text())
    if info.get("serial") != serial or info.get("maas_capture_id") != ticket:
        raise ValueError("recording does not belong to this capture")


def remove_verified(robot, serial, session, ticket, expected):
    allowed = {"g202": "G2EXAMPLE00202", "g203": "G2EXAMPLE00203"}
    if robot not in allowed or serial != allowed[robot]:
        raise ValueError("unexpected robot")
    if not re.fullmatch(r"\d{8}_\d{6}_" + re.escape(serial), session):
        raise ValueError("invalid session")
    path = Path("/data/recordings") / session
    if not shutil.rmtree.avoids_symlink_attacks or path.resolve(strict=True) != path:
        raise ValueError("unsafe recording directory")
    if os.path.ismount(path) or path.stat().st_uid != os.getuid():
        raise ValueError("unexpected recording owner or mount")
    check_capture(path, serial, ticket)
    if tree_digest(path) != expected:
        raise ValueError("recording changed after transfer")
    check_capture(path, serial, ticket)
    shutil.rmtree(path)
    print("MAAS_CLEANED=" + session)
