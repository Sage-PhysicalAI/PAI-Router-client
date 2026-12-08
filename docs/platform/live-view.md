---
title: "Live view"
description: "Read camera streams, request latency and task success rate for your organization's online robots."
---

The live view shows the current organization's robot images, request latency and task success rate in read-only form. Move the robot or stop it from the robot side.

## Open the live view

1. Sign in to the user console and select the organization that owns the robot in the top bar.
2. Before starting a run, open **Baigong API → Live view**. The page's **Connected** state means the browser has joined the monitor; the online session count can still be 0.
3. Start the runner on the robot PC so it connects to the organization gateway and keeps the session open. Pick the online session by robot label and model route and check the latest observation time. `robotctl check` performs the handshake and exits; for a local `make demo`, read the result in the terminal.

Organization members can view sessions in their organization. Platform administrators select an organization in the console first.

## Page contents

| Section | Contents |
| --- | --- |
| Top metrics | Online sessions, task success rate, total requests and errors, latency p50/p99 |
| Robot selector | Sessions currently connected over `/act` or native OpenPI, with their model and run state |
| Camera streams | Camera images from the selected robot's latest observation, shown by the camera roles the model requires |
| Request latency | Server processing latency for the selected session's latest `/act` request |
| Session state | Robot, model, time online, requests/errors, latest latency, observation time, checkpoint and revision |
| Current task | The current instruction reported by the robot, completed episodes, task success rate and request errors |
| Model table | Online sessions, requests, errors, success rate and latency for each model in the organization |

## Metric definitions

- **Online sessions** includes idle sessions that keep their connection open. Request and error counts also include recently ended sessions.
- **Latency p50 / p99** measures how long the server takes to process one observation and return actions. The terminal summary's `server_p50_ms` includes gateway translation and waiting for the backend; `rtt_p50_ms` is the client round trip, and `network_p50_ms` is the median estimate from subtracting one from the other. All values are milliseconds.
- **Task success rate** is computed over episodes that reported a result. `–` means no episode result has arrived yet. An operator can submit a verdict with `robotctl run --ask-success`; custom programs report `episode_result` over `/act` at the end of an episode.
- **Camera streams** show the most recently uploaded observation image and update when a new observation arrives. To verify that actions execute, compare the new state after the driver runs or the same simulation process's image.

For run diagnostics, use the terminal output of `robotctl check` and `robotctl run`. Daily request counts are on **Usage**. After a short session ends, use the terminal summary to check the result.

## Missing data

| Symptom | Check |
| --- | --- |
| The page keeps showing that no robots are online | Has the robot connected to the data plane with `robotctl run`? Does the key allow that model route? |
| A session exists but no image appears | Check camera capture and the latest sent observation. `dry_run` can still send images. |
| The task success rate stays at `–` | Does the robot send `episode_result` at the end of an episode? |
| The latency chart has no data | Has the selected session sent an `/act` request? |
| The page says you are not authorized to view this organization | Ask the organization administrator to check your membership. |
| The page says live data is temporarily unavailable | Retry later. If it persists, ask the platform administrator to check the data plane and the live monitoring proxy. |

When you report a problem, include the organization, the robot's `robot_id`, the time, and the output of `robotctl run`. Add the session ID if a session exists. Remove key values from logs before sending.
