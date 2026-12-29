---
title: "Custom models"
description: "Connect an organization's own OpenAI / Anthropic model, configure the model card, and call it through Baigong."
---

Connect an existing robot-model API to Baigong and call it through the same MaaS-client. Models and credentials belong to the current organization. You can call a model directly or add it to automatic model selection.

Enter the endpoint and model card, validate the card, then test connectivity. To check the action format, run a single inference test. Enable the model, save and copy the call ID.

## 1. Before you start {#before-you-start}

Collect the following, usually from the model-service provider:

- **Model endpoint**: an HTTP(S) address compatible with OpenAI Chat Completions or Anthropic Messages, the model name in that endpoint, and an API key (leave it empty if the service has no auth).
- **Input requirements**: which cameras, image sizes, state fields and ordering the model needs.
- **Action format**: how many numbers each step returns, what each column means, the units, the coordinate frame, absolute or delta actions, and the control rate.
- **Physical dimensions** include the total joint count for joint state or control and the channel count for gripper state or control.

The endpoint must return a **numeric action matrix** from images, robot state and an instruction. A general chat model supporting the OpenAI / Anthropic protocol does not mean it can control a robot. If the service's input or output differs from the contract below, the provider must add an adapter in front of it.

Organization owners, organization admins and platform admins can edit these settings. Other members can view them.

## 2. Basic information {#basic-info}

On the [Models page](https://pai-router.shlab.org.cn/models), choose **Connect a custom model**. This guide covers OpenAI and Anthropic compatible action services. For Poke / RoboAPI, DreamLabs or Wall-X, choose the matching provider and review its preset.

| Field | What to enter | Example |
| --- | --- | --- |
| Model name | The name shown in the console; yours to choose | My FR3 pick model |
| API protocol | The protocol the service actually supports | OpenAI or Anthropic |
| Model name in the API | The `model` parameter of the model API; do not invent one | `my-fr3-policy` |
| API address | An address the Baigong server can reach | `https://policy.example.com/v1` |
| API key | The **model provider's key**, not a Baigong client key | Empty if the service has no auth |
| Model-card YAML | Enter the service’s input and output requirements | See the [single-arm and dual-arm examples](#model-card) |
| Enable model | Whether the organization may call and select it | Turn off to keep the configuration without using it |

**Endpoint joining rules:**

| Protocol | Address you enter | Actual request address |
| --- | --- | --- |
| OpenAI | `https://policy.example.com/v1` | `https://policy.example.com/v1/chat/completions` |
| OpenAI | `https://policy.example.com/v1/chat/completions` | Unchanged |
| Anthropic | `https://policy.example.com` or `https://policy.example.com/v1` | `https://policy.example.com/v1/messages` |
| Anthropic | `https://policy.example.com/v1/messages` | Unchanged |

OpenAI does not append `/v1` for you; enter the service's real address. The address cannot contain a username, password, query string or fragment. Public HTTP(S) hosts are allowed by default; an internal host must be allowed by a platform administrator.

The saved API key is encrypted and never shown again. The server decrypts it when calling the model. Leave the field empty while editing to keep the current value; enter a new value to replace it; tick **Clear saved API key** to remove the credential on save.

## 3. How to write the model-card YAML {#model-card}

The model card declares what the service accepts and returns. The robot type card describes the device. A route can serve several robot types when their cameras, state, action space and field dimensions match. The gateway checks the driver’s declared capabilities during the handshake. Drivers handle coordinate conversion.

Use `io` for robot-facing fields and `adapter` for conversions to and from the model’s native format. Custom cards reject `embodiments`, `verification` and `support_embodieds`. Recreate older cards in this format before saving.

### Single-arm pose control

In this FR3 example, the service receives one wrist image as `image`. Each observation and each target has eight values in the order `[x, y, z, qx, qy, qz, qw, gripper]`. Position is in meters in the robot base frame. The quaternion uses `xyzw` order. The gripper ranges from 0 (closed) to 1 (open). The service returns one absolute target per call.

```yaml
schema: maas-model/1
id: my_fr3_policy
io:
  pose_frame: robot_base
  images:
    wrist: {size: [224, 224]}
  state:
    - {field: eef_pose, dim: 7}
    - {field: gripper, dim: 1}
  action:
    space: eef_pose
    layout:
      - {field: eef_pose, dim: 7, mode: absolute}
      - {field: gripper, dim: 1, mode: absolute}
  horizon: 1
  control_hz: 30
adapter:
  images: {wrist: image}
  state:
    fields:
      eef_pose: {rotation: quat}
      gripper: {range: [0, 1]}
  action:
    fields:
      eef_pose: {rotation: quat}
      gripper: {range: [0, 1]}
routing:
  skills: []
```

### Dual-arm joint control with native camera sizes

For a robot such as `lab_dual` with two six-axis arms, list the 12 active joints in base-to-flange order, left arm first. Send the two grippers in a separate field, also left first. The driver must account for joint direction and zero position. This example assumes the service consumes the same camera names and a 14-column vector ordered `[L1…L6, R1…R6, left_gripper, right_gripper]`.

```yaml
schema: maas-model/1
id: lab_policy
io:
  images:
    front: {size: any}
    wrist_left: {size: any}
    wrist_right: {size: any}
  state:
    - {field: joint_pos, dim: 12}
    - {field: gripper, dim: 2}
  action:
    space: joint_pos
    layout:
      - {field: joint_pos, dim: 12, mode: absolute}
      - {field: gripper, dim: 2, mode: absolute}
  horizon: 1
  control_hz: 20
```

### Field reference

| Field | What to enter |
| --- | --- |
| `id` | A card identifier of 1–64 letters, digits, dots, underscores or hyphens, starting with a letter or digit. For calls, copy the route ID generated on save. |
| `io.images` | One entry per required role. Fixed sizes use `[height, width]` and can differ by role. To keep native resolution, set **every** role to `size: any`. Each image can have up to 1,166,400 pixels. A 1280 × 720 image fits. Downsize a 1920 × 1080 image before sending. |
| `adapter.images` | Map each camera role to the key the model expects. Omit unchanged names. |
| `io.state` | List fields in input order. Each uses `field` and `dim`. A sensor segment instead uses `field: sensor`, `sensor` and `channel`. |
| `io.action.space` and `io.action.layout` | Set the arm action space and list output segments in order, each with `field`, `dim` and `mode: absolute` for physical targets. Include `gripper` when the model commands it. `libero_osc` with `normalized_delta` is reserved for LIBERO simulation. |
| `dim` | For joint data use the total arm joint count. A service that handles variable joint counts can use `dim: any` consistently on all `joint_pos` and `joint_vel` segments. Gripper width stays fixed. Pose widths are 7 for `eef_pose` and 14 for `bimanual_eef_pose`. |
| `io.pose_frame` | Optional [reference frame](../models/compatibility.md) note for end-effector poses. Matching ignores this field. Use `same_as_input` only if the service reads and returns poses in the input frame. |
| `io.horizon` and `io.control_hz` | Number of action steps per call and execution rate in steps per second. |
| `adapter.state.fields` and `adapter.action.fields` | Set model-specific pose rotation (`quat`, `rpy` or `axis_angle`) and gripper `range` in closed-to-open order. Set inputs and outputs separately. |
| `adapter.state.pad_to` | Right-pad the native state with zeros to the declared width, when needed. |
| `adapter.action.expected_width` | Exact number of columns the service returns, including trailing padding. For a 14-column output and a state padded to 32, omit this setting. Set it to 32 only if the service returns 32 columns. |

If the service expects `[L1…L6, left_gripper, R1…R6, right_gripper]`, set `joint_layout: interleaved_grippers` under both `adapter.state` and `adapter.action`. This requires two equal arms with a fixed joint count and two gripper channels.

For incremental pose outputs, set `mode: delta` under `adapter.action.fields.eef_pose`. Specify `delta_ref` as `observation` or `previous_row`, and set `translation_frame` and `rotation_compose` to `base` or `tool` as defined by the provider. The gateway needs the current pose and sends absolute targets to the driver. The robot or its driver handles inverse kinematics.

### Choosing skill tags {#routing-skills}

Start with `routing.skills: []` and test the route directly. After verifying a skill on representative tasks, use the planner’s spelling, for example `skills: [pick, place]`. The orchestrator first checks permissions, compatibility and availability. It favors matching skill labels and can use other eligible candidates if no label matches.

After creating a task on the client, you can print the plan directly without another planning call:

```python
# task is the dict returned by the existing tasks.create_task(...)
models = {a["subtask_id"]: a["route"] for a in task["assignments"]}
for subtask in task["plan"]["subtasks"]:
    print(subtask["id"], subtask["goal"], subtask["skills"], models.get(subtask["id"]))
```

Report the real outcome with `TaskClient.result(...)`; only then does historical performance enter task memory. A plain `run_episode()` call does not create this task report. Finishing the loop, receiving an action or reaching the maximum step count does not mean the task succeeded. Success should come from a simulation verdict, sensor rules or human confirmation.

Platform planning uses **87 recommended skills plus the skills declared by this task's candidate models**, and can accept new labels when needed. Common labels include `pick`, `place`, `push`, `pull`, `press`, `insert`, `pour`, `wipe` and `fold`. They are not a mandatory allow list.

**Reuse the spelling of labels already present in plans**; use lowercase or `lower_snake_case`. Do not write the same action as `Pick`, `pick_object`, `grab_item` and more, and do not create one label per object such as `pick_red_cube`. Skills match by label, so too many fine-grained labels split the history. Success rates for different objects or scenes still need to be judged per task; one label does not prove every scene works.

## 4. What the model API actually sends and receives {#http-contract}

This section is for model-service developers. Baigong uses non-streaming requests; each request carries the observation and instruction independently, with no chat history. A custom HTTP adapter does not automatically implement vendor-specific sessions, acknowledgement receipts or extra kinematics transforms.

### Observation in the request

For the single-arm FR3 example, the gateway sends this JSON as the first user text block.

```json
{
  "image": {"image": "image"},
  "state": [0.4, 0.0, 0.3, 0.0, 0.0, 0.0, 1.0, 1.0],
  "prompt": "pick up the red cube"
}
```

A block of `Image: image` text follows with the matching image content. Multiple cameras use their own field names. Images are base64 PNG in the request body, not external URLs that can be downloaded.

| Protocol | Request shape | Authentication |
| --- | --- | --- |
| OpenAI | `model`, `stream: false`, `messages`; user `content` contains `text` and `image_url`, where the image URL is `data:image/png;base64,...` | `Authorization: Bearer <model API key>` |
| Anthropic | `model`, `max_tokens: 8192`, `system`, `messages`; user `content` contains `text` and `image` with a base64 `source` | `x-api-key: <model API key>` and `anthropic-version: 2023-06-01` |

With no key, the corresponding auth header is omitted. Baigong prompts the model to return action JSON; **the model-card YAML itself is not sent as a prompt**, so the service must already know the configured state and action layout.

### Returned actions

The model's body must be one complete JSON object:

```json
{"actions": [[0.4, 0.0, 0.3, 0.0, 0.0, 0.0, 1.0, 1.0]]}
```

The FR3 example uses `horizon: 1` and returns one row of eight values. The action matrix must be nonempty, with equal row widths and finite numbers.

OpenAI puts this JSON in the `choices[0].message.content` string; Anthropic puts it in a `text` block in the `content` array. Do not wrap the JSON in a Markdown code fence or explanation. A structured tool result returning the same object also works; Baigong only reads the data and does not execute tools.

If the service returns only descriptive text, needs special parameters, or uses another action layout, filling in OpenAI / Anthropic is not enough; the provider must adapt the service.

## 5. Validate, test and save {#validate-and-save}

Fill in the basic information before running these checks.

1. **Validate model card** checks the YAML, field widths and conversions locally on the platform.
2. **Test connection** checks reachability and, where supported, model access without requesting inference.
3. **Test one inference** sends synthetic observations to the provider and checks the returned actions. This may incur a charge and does not move a robot. Use this step if the provider cannot verify access without inference.
4. Turn on **Enable model** and save it for the current organization.

## 6. Call it from MaaS-client {#client-usage}

After saving, open the model card and copy the **client call ID** (`custom_...`) at the bottom. The Baigong client still uses the organization's **Baigong API key**; the model provider's key is stored in the console and never sent to the client. The client key must also allow this model and robot.

### Call one custom model

This example uses a `robot.yaml` that already has the driver, cameras, gateway address and Baigong API key configured. For robot configuration, see [Robot setup](robot-setup.md).

```python
from vla_maas_robot import Robot

model_id = "custom_<the call ID from the console>"
robot = Robot.from_config("robot.yaml")

with robot:
    robot.connect(model=model_id)
    result = robot.run_episode("pick up the red cube", max_steps=300, mode="dry_run")
    print(result)
```

`dry_run` calls the model but does not move the robot. After checking the data and actions, configure execution as described in [Safety and modes](../guides/safety.md). To run different subtasks, switch models with `robot.use_model(model_id)`; the same robot object reuses the existing model connection.

### Select public or custom models automatically

Set `constraints.model_pool` in the task-orchestration create request:

| Value | Candidate scope |
| --- | --- |
| `all` (default) | Authorized public models + the organization's custom models |
| `public` | Only authorized public models |
| `custom` | Only the organization's custom models |

An example `constraints` value for `TaskClient.create_task()`:

```python
constraints = {
    "model_pool": "custom",
    "allowed_models": ["custom_<the call ID from the console>"],
}
```

Pass it to the existing task flow as `create_task(..., constraints=constraints)`; omit `allowed_models` to allow any model in the pool. The model pool affects automatic selection only; a directly specified model still runs by its call ID.

Candidate models must first pass authorization, robot compatibility and availability checks, then are chosen by skill and history. When no skill matches, selection falls back only within the available candidates; if the selected pool has no usable model, it does not call another pool.

## 7. Common problems {#troubleshooting}

| Symptom | Check |
| --- | --- |
| Cannot find the entry or cannot edit | Confirm the current organization and role; members can view, owners or admins can edit. |
| YAML validation fails | Check indentation, `schema`, field names, joint and gripper widths and consistent resolution mode across camera roles. |
| Validation fails because name or address is missing | Complete **Basic information** first; the current validation request checks those required fields too. |
| `private API host is not permitted` | The address is internal; ask an administrator to allow the host. `localhost` refers to the Baigong server, not the user's computer. |
| Connection test returns HTTP 401 / 403 | Check the model service's API key and permissions; do not paste a Baigong client key. |
| Connection test returns HTTP 404 | Check the protocol and path, especially whether the OpenAI address includes the `/v1` the service requires. |
| `actions` JSON or action column count error | Check that the body is complete JSON and that the column count, rotation, gripper dimensions and `layout` agree. |
| Saved but not selected automatically | Confirm it is enabled, online, in the right model pool, allowed for the client, and compatible with this robot. |
| YAML validates but the run is wrong | The model card only describes the data format; it does not guarantee model capability. Check units, absolute/delta, coordinate frames, cameras and real task performance. |
| Unsure what `routing.skills` should contain | Start with `[]`, read the subtask skill labels from a plan, and add labels from real success rates; do not list every skill. |

Deleting removes the current organization's configuration; prefer disabling it when it is temporarily unused. Public models are still maintained by platform administrators, and custom models do not appear in the global **Existing backends** list.
