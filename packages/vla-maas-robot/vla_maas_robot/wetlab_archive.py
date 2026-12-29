"""Single SSH transfer of a stopped G2 recording. Never unpack links or devices."""
from __future__ import annotations

import gzip
import re
import shlex
import shutil
import tarfile
import tempfile
from pathlib import Path


def unpack(src, dest, session):
    if not re.fullmatch(r"\d{8}_\d{6}_[A-Za-z0-9_-]+", session):
        raise ValueError("invalid recording name")
    base = Path(dest) / session
    base.mkdir(mode=0o700, exist_ok=False)
    with gzip.open(src, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for m in archive:
                parts = m.name.split("/")
                if (parts[0] != session or any(p in ("", "..", ".") for p in parts)
                        or not (m.isdir() or m.isreg())):
                    raise ValueError("unsafe recording archive member")
                target = base.joinpath(*parts[1:])
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(m) as inp, target.open("xb") as out:
                        shutil.copyfileobj(inp, out, 1024 * 1024)
        # Force gzip CRC and end-of-stream checks even after the tar end marker.
        while stream.read(1024 * 1024):
            pass
    if not (base / "session.json").is_file():
        raise ValueError("incomplete recording archive")


def copy_archive(ssh, password, remote, dest, timeout, execute):
    remote = Path(remote)
    if not re.fullmatch(r"\d{8}_\d{6}_[A-Za-z0-9_-]+", remote.name):
        raise ValueError("invalid recording name")
    # Keep SSH's controlling terminal for authentication, never for binary data.
    # pipefail ensures a missing/changed source is a transfer failure.
    pipeline = "set -o pipefail; tar -C {} -cf - -- {} | gzip -1".format(
        shlex.quote(str(remote.parent)), shlex.quote(remote.name))
    with tempfile.TemporaryDirectory(dir=dest, prefix=".capture-") as staging:
        blob = Path(staging) / "capture.tar.gz"
        cmd = ["sh", "-c", 'file=$1; shift; exec "$@" > "$file"', "capture",
               str(blob), *ssh, "bash -c " + shlex.quote(pipeline)]
        rc, msg = execute(cmd, password, timeout)
        if rc:
            return rc, msg
        unpack(blob, staging, remote.name)
        target = Path(dest) / remote.name
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        (Path(staging) / remote.name).rename(target)
        return 0, str(blob.stat().st_size)
