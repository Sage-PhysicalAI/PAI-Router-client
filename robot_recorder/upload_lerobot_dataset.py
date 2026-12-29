#!/usr/bin/env python3
"""Upload one LeRobot v3 dataset directory to S3 (path-style endpoint, credentials from env).

Used by the wet-lab edge runner after a run's robot recordings were converted;
the target URI is the run's backflow session directory, e.g.
``s3://example-bucket/maas-backflow/20261222/session=<run_id>/robots/g202/``.

Environment: ``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY`` (or any boto3
credential source), ``MAAS_BACKFLOW_S3_ENDPOINT`` or ``--endpoint``. Objects whose
remote size already matches the local file are skipped, so a retried upload is
idempotent; all objects are re-listed afterwards to verify sizes. Nothing is
deleted. Prints ``MAAS_RESULT {json}`` with file counts, bytes and the dataset
``data/`` parquet paths (relative to the dataset directory).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

RESULT_PREFIX = "MAAS_RESULT "


def make_client(endpoint: str):
    import boto3
    from botocore.config import Config

    access_key = os.environ.get("AWS_ACCESS_KEY_ID")
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY")
    if not access_key or not secret_key:
        raise SystemExit("AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY are not set")
    if not endpoint:
        raise SystemExit("S3 endpoint is not configured")
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            connect_timeout=8,
            read_timeout=120,
            retries={"mode": "standard", "total_max_attempts": 4},
        ),
    )


def _list_existing(client, bucket: str, prefix: str) -> dict[str, int]:
    out: dict[str, int] = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents") or []:
            out[obj["Key"]] = int(obj.get("Size") or 0)
    return out


def verify_content(client, bucket, key, path):
    import hashlib
    from contextlib import closing

    def digest(stream):
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        return checksum.digest()

    with path.open("rb") as src, closing(client.get_object(Bucket=bucket, Key=key)["Body"]) as obj:
        if digest(src) != digest(obj):
            raise RuntimeError("uploaded object SHA-256 mismatch")


def upload_dataset(client, local_dir: str | Path, uri: str, *, verify_sha256=False) -> dict:
    parts = urlsplit(uri.rstrip("/") + "/")
    if parts.scheme != "s3" or not parts.netloc or parts.username or parts.query or parts.fragment:
        raise SystemExit(f"invalid s3 uri: {uri}")
    bucket = parts.netloc
    prefix = parts.path.strip("/")
    root = Path(local_dir)
    if not root.is_dir():
        raise SystemExit(f"dataset directory not found: {root}")
    files = sorted(p for p in root.rglob("*") if p.is_file())
    if not files:
        raise SystemExit(f"dataset directory is empty: {root}")

    def key_for(rel: str) -> str:
        return f"{prefix}/{rel}" if prefix else rel

    from boto3.s3.transfer import TransferConfig

    transfer = TransferConfig(
        multipart_threshold=64 * 1024 * 1024,
        multipart_chunksize=64 * 1024 * 1024,
        max_concurrency=8,
        use_threads=True,
    )
    existing = _list_existing(client, bucket, prefix + "/" if prefix else "")
    uploaded = 0
    skipped = 0
    total_bytes = 0
    for path in files:
        rel = path.relative_to(root).as_posix()
        key = key_for(rel)
        size = path.stat().st_size
        total_bytes += size
        if existing.get(key) == size:
            skipped += 1
            continue
        client.upload_file(str(path), bucket, key, Config=transfer, ExtraArgs={"ChecksumAlgorithm": "SHA256"})
        uploaded += 1

    listed = _list_existing(client, bucket, prefix + "/" if prefix else "")
    missing = [
        path.relative_to(root).as_posix()
        for path in files
        if listed.get(key_for(path.relative_to(root).as_posix())) != path.stat().st_size
    ]
    if missing:
        raise SystemExit(f"upload verification failed for {len(missing)} files: {missing[:5]}")
    if verify_sha256:
        for path in files:
            verify_content(client, bucket, key_for(path.relative_to(root).as_posix()), path)
    data_parquets = sorted(
        rel for rel in (p.relative_to(root).as_posix() for p in files)
        if rel.startswith("data/") and rel.endswith(".parquet")
    )
    video_keys = sorted({
        p.relative_to(root).parts[1]
        for p in files
        if len(p.relative_to(root).parts) > 1 and p.relative_to(root).parts[0] == "videos"
    })
    return {
        "dataset_uri": uri.rstrip("/") + "/",
        "bucket": bucket,
        "prefix": prefix,
        "files": len(files),
        "uploaded": uploaded,
        "sha256_verified": len(files) if verify_sha256 else 0,
        "skipped": skipped,
        "bytes": total_bytes,
        "data_parquets": data_parquets,
        "videos": video_keys,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local-dir", required=True, help="LeRobot v3 dataset directory")
    parser.add_argument("--verify-sha256", action="store_true")
    parser.add_argument("--uri", required=True, help="target S3 URI prefix, ending with '/'")
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("MAAS_BACKFLOW_S3_ENDPOINT"),
        help="path-style S3 endpoint URL",
    )
    args = parser.parse_args(argv)
    if not args.endpoint:
        parser.error("set MAAS_BACKFLOW_S3_ENDPOINT or pass --endpoint")
    try:
        client = make_client(args.endpoint)
        result = upload_dataset(client, args.local_dir, args.uri, verify_sha256=args.verify_sha256)
    except SystemExit as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - report the type only; SDK messages may carry credentials
        print(f"error: upload failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
