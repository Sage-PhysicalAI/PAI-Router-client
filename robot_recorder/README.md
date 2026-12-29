# robot_recorder

Scripts used by the wet-lab edge runner (`vla_maas_robot.wetlab_recorder`) to
record, convert and upload robot trajectories for a wet-lab run.

| File | Runs on | Role |
| --- | --- | --- |
| `record_robot_data.py` | robot (`agi@192.0.2.20x`, deployed as `/home/agi/record_robot_data_20261218_v2.py`) | Read-only GDK + ROS bag recorder. Writes a session directory with `state/*.jsonl`, `videos/gdk_{head,hand_left,hand_right}_color.{mp4,csv}`, `raw/`, `map/`, `config/`, `session.json`. |
| `convert_recordings_to_lerobot_v3.py` | edge host | Shared field definitions and helpers (state loading, video retiming, stats, parquet writers). |
| `convert_run_to_lerobot_v3.py` | edge host | Converts ONE session into a single-episode LeRobot v3.0 dataset (GDK 81-dim `observation.state`, `top_head`/`hand_left`/`hand_right` cameras). Prints `MAAS_RESULT {json}`. |
| `upload_lerobot_dataset.py` | edge host | Uploads a dataset directory to S3 (`s3://example-bucket/maas-backflow/...`), skips same-size files, verifies sizes. Prints `MAAS_RESULT {json}`. |
| `test_run_recording_pipeline.py` | dev | Converter + uploader tests (synthetic session). |

The edge runner is configured through `MAAS_WETLAB_RECORDER_*` environment
variables (see `packages/vla-maas-robot/README.md` and `maas-server/wetlab/README.md`).
Set `MAAS_BACKFLOW_S3_ENDPOINT` before uploading. The example serials in
`wetlab_receipt.py` are placeholders. Before enabling remote cleanup, review
and replace the allowlist with the verified serials for your deployment.
Use FFmpeg 5.1 or newer for frame extraction.

Run the converter tests from the repository root.

```bash
.venv/bin/python -m pytest robot_recorder/test_run_recording_pipeline.py -q
```

`record_robot_data.py` change (2026-12-23): write each camera CSV before
releasing its video writer and wait up to 180 s for the GDK thread on stop, so
the last camera's timestamp CSV is not lost when a run ends.
