---
title: "Custom models"
description: "Connect an organization's own OpenAI / Anthropic model, configure the model card, and call it through Baigong."
---

Connect an existing robot-model API to Baigong and call it through the same MaaS-client. Models and credentials belong to the current organization. You can call a model directly or add it to automatic model selection.

**Shortest path: fill in the endpoint → write the model card → validate → test the connection → save → copy the call ID.**

## 1. Before you start {#before-you-start}

Collect the following, usually from the model-service provider:

- **Model endpoint**: an HTTP(S) address compatible with OpenAI Chat Completions or Anthropic Messages, the model name in that endpoint, and an API key (leave it empty if the service has no auth).
- **Input requirements**: which cameras, image sizes, state fields and ordering the model needs.
- **Action format**: how many numbers each step returns, what each column means, the units, the coordinate frame, absolute or delta actions, and the control rate.
- **Robot type**: which robot the model actually supports, chosen from the types registered on the platform.

The endpoint must return a **numeric action matrix** from images, robot state and an instruction. A general chat model supporting the OpenAI / Anthropic protocol does not mean it can control a robot. If the service's input or output differs from the contract below, the provider must add an adapter in front of it.

Organization owners, organization admins and platform admins add and edit these settings; ordinary organization members can view them. A robot type that is not yet in the robot list must first be registered by a platform administrator.

## 2. Basic information {#basic-info}

Open the [Models page](https://baigong.shlab.org.cn/models) and click **Connect a custom model**.

| Field | What to enter | Example |
| --- | --- | --- |
| Model name | The name shown in the console; yours to choose | My FR3 pick model |
| API protocol | The protocol the service actually supports | OpenAI or Anthropic |
| Model name in the API | The `model` parameter of the model API; do not invent one | `my-fr3-policy` |
| API address | An address the Baigong server can reach | `https://policy.example.com/v1` |
| API key | The **model provider's key**, not a Baigong client key | Empty if the service has no auth |
| Model-card YAML | Paste the model's own image, state and action contract as text | No platform template picker |
| Supported robot types | Tick only the robots the model actually supports | Franka FR3 |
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

**The model card is a data contract**: it tells Baigong how to pass robot images and state to the model, and how to interpret the actions the model returns. It is not model weights, and it is not the robot driver configuration. Adding a skill or a robot type does not teach the model that capability.

Switch to **Model-card YAML** and **paste the text directly**. File upload is not supported, and there is no platform template list. The robot checkboxes and the YAML `embodiments` stay in sync in both directions. Ticking a robot type creates a minimal draft; it **does not generate image, state or action settings**.

### For the first integration, fill it in this order

1. **Get the input and output contract from the model provider.** At minimum confirm the camera roles and sizes, the state-vector order, the number and meaning of each action row's columns, the units, the coordinate frame, and whether actions are absolute or delta. An API address and key alone are not enough.
2. **Copy the example below into the editor.** It is a hypothetical FR3 endpoint, not a real platform model. If your model does not use this format, change it before use.
3. **Fill in identity and robot types.** Change `id` and `display_name` to your model; use the robot-type IDs shown on the page for `embodiments`, or sync them with the checkboxes.
4. **Align inputs first, then outputs.** Put cameras under `io.images`, the state order under `io.state`, and the returned matrix columns under `io.action.layout`; finally check `horizon` and `control_hz`.
5. **Leave skills empty when unsure.** Use `routing: {skills: []}` and call the model by ID first to verify the action path; add skills later as described in [How to fill routing.skills](#routing-skills).
6. **Validate first, then test the connection.** Validation does not call the model API; the connection test does. Ask the provider about unclear fields instead of driving a robot with guessed formats.

| What the provider tells you | Where it goes | What the example means |
| --- | --- | --- |
| Receives one 224×224 wrist image named `image` | `io.images.wrist` | `wrist` is the client camera role; `key: image` is the field name sent to the model |
| State is position, quaternion and gripper: 8 numbers | `io.state` | `eef_pose` with `quat` is 7 dimensions, plus one for `gripper` |
| Returns 10 rows, each with the same 8 numbers, all absolute targets | `io.action.layout`, `io.horizon` | The action column order is configured separately from the state; it is not inferred |
| The controller executes 30 steps per second | `io.control_hz` | Not the model's HTTP request rate |

YAML uses space indentation; two spaces per level is a good default, and tabs are not allowed. `#` starts a comment; `[pick, place]` is a list; field names are case-sensitive. The fixed schema version is `schema: maas-model/1`.

### Full example: single-arm end-effector pose model

Assume the service controls a Franka FR3, reads one 224 × 224 wrist image and an 8-dimensional state of "end-effector position + quaternion + gripper", and returns 8 absolute action columns in the same order at 30 steps per second.

**This is a format example; not every FR3 model uses this data.** The image size, order, action mode and rate must match the service's actual definition.

```yaml
schema: maas-model/1
id: my_fr3_policy
display_name: My FR3 pick model
model_type: custom_policy

io:
  images:
    wrist:
      key: image             # image field name sent to the model
      size: [224, 224]        # [height, width]
  state_key: state           # state field name sent to the model
  state:
    - {field: eef_pose, rotation: quat}
    - {field: gripper, range: [0, 1]}
  prompt_key: prompt         # instruction field name sent to the model
  action:
    space: eef_pose
    layout:
      - {field: eef_pose, mode: absolute, rotation: quat}
      - {field: gripper, mode: absolute, range: [0, 1]}
  horizon: 10                # action steps predicted per call
  control_hz: 30             # action steps executed per second

embodiments:
  fr3: {status: experimental}

routing:
  skills: []                 # leave empty while unsure; add skills after verification
```

The state and each action row in this example are, in order:

```text
[x, y, z, qx, qy, qz, qw, gripper]
```

Positions are in meters and the quaternion order is `xyzw`; gripper `0` means closed and `1` means open. The pose must use the client robot's base frame. If the model uses a task-specific frame, adapt the service or provide the correct transform; renaming fields is not enough.

### Field reference

| Field | Purpose and requirements |
| --- | --- |
| `schema` | Required; always `maas-model/1`. |
| `id` | Required; the model card's own identifier. 1–64 letters, digits, `.`, `_` or `-`, starting with a letter or digit. **Not the `custom_...` call ID created after saving.** |
| `display_name` | Optional card display name. The console card prefers the **Model name** from the basic information. |
| `model_type` / `checkpoint` | Optional model type and weight notes. They do not replace the API address or `model` parameter, and do not download weights. |
| `io.images` | Maps image roles to model field names. `wrist` / `front` and so on are client camera roles; `key` is the field name the service receives; `size` is `[height, width]`. Images are resized proportionally and padded as required. |
| `io.state` | A list of state segments, concatenated in order into one vector. Common fields are `joint_pos`, `eef_pose` and `gripper`; what is actually available depends on the robot. |
| `io.state_key` / `prompt_key` | Field names for state and instruction in the model input; default to `state` / `prompt`. |
| `io.state_dim` | Optional zero-padded length of the state vector. Set it only when the model needs a fixed padded size; it cannot be smaller than the actual state width. |
| `io.action.space` | Action space, such as `joint_pos` or `eef_pose`. The selected robot must support it. |
| `io.action.layout` | Required; describes the action segments in the returned matrix's column order. Each segment states `field` and `mode`; include the gripper segment. |
| `rotation` | Rotation representation in a pose: `quat` (xyzw quaternion), `axis_angle` (3D rotation vector in radians) or `rpy` (3D Euler angles in radians). Configure state and action separately. |
| `mode` | `absolute` for absolute targets; `delta` for increments. It must match the model output; do not mix them. |
| `range` | The gripper's `[closed value, open value]` in the model's native data. Baigong converts it to and from the standard `[0, 1]`. |
| `io.horizon` | Action steps predicted per call; it should match the action chunk the service returns. |
| `io.control_hz` | Robot action execution rate, not the HTTP request rate. |
| `embodiments` | Required; at least one registered robot-type ID. `experimental` means under test; `verified` means verified; `sim_only` means simulation only. These are declarations, not a replacement for compatibility checks. |
| `routing.skills` | Optional skill tags used for model selection. Start with `[]`; maintain them from planning labels and real outcomes as described below. They do not change the model's action capability. |
| `description`, `tags`, `training` | Optional notes; they do not affect endpoint authentication. |

Delta actions also need a reference: `delta_ref: observation` means each row is relative to the current observation; `previous_row` means each row accumulates from the previous one. For end-effector poses, `translation_frame: base / tool` and `rotation_compose: base / tool` declare the base or tool reference. A wrong choice can pass format validation but drive the wrong direction; the model provider should confirm it.

One card can support several robots by listing multiple types under `embodiments`; if one type needs a different format, override the shared settings under that type with `io`. Specialized formats such as LIBERO's `libero_osc` need the provider's own contract and cannot be used directly as real-arm actions.

### What should go in routing.skills? {#routing-skills}

**It means "which actions this model has been verified to do well", not a full skill list you must guess.** Writing `fold` does not teach a pick-only model to fold; do not fill every skill just to join every task.

For a first integration, keep the list empty or include only capabilities the provider has verified:

```yaml
routing:
  skills: []
```

An empty list means "no declared skills", not "supports every skill". It does not stop you from calling the model directly by ID. During automatic selection, if other available models declare a matching skill, those are scored first. Only when no skill matches does selection fall back to candidates that already passed permission, robot compatibility and online checks.

**Maintain the list from real runs:**

1. Plan a task with the orchestrator and read the returned `skills` labels. For example, "pick up the red cube" may be `pick`, and "put it in the basket" may be `place`.
2. Run those tasks with your model and record the robot type, object, environment, labels, success/failure and duration. Put task goals and objects in the instruction, and reuse short action names for skills.
3. After confirming behavior on several representative samples, add the labels by hand. For example, if `pick` succeeds 8/10 and `place` 9/10, use the failure reasons to decide whether to declare them; these numbers are examples, not automatic platform thresholds.
4. If a capability later proves unstable, remove its label from the YAML. A success-rate update does not modify your model card automatically.

```yaml
# After verifying pick and place in real runs, change to:
routing:
  skills: [pick, place]
```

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

With the YAML above, the first user text is the following JSON (values are illustrative):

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

Only one row is shown here to explain the shape; the `horizon: 10` example should return 10 rows of 8 columns. All values must be finite, the matrix non-empty and all rows the same length; each column follows `io.action.layout`.

OpenAI puts this JSON in the `choices[0].message.content` string; Anthropic puts it in a `text` block in the `content` array. Do not wrap the JSON in a Markdown code fence or explanation. A structured tool result returning the same object also works; Baigong only reads the data and does not execute tools.

If the service returns only descriptive text, needs special parameters, or uses another action layout, filling in OpenAI / Anthropic is not enough; the provider must adapt the service.

## 5. Validate, test and save {#validate-and-save}

| Action | What it checks | Calls the model API? |
| --- | --- | --- |
| **Validate model card** | YAML structure, fields and robot compatibility, plus format conversion with test data | No |
| **Test connection** | Builds a test observation from the card, calls the endpoint for each declared robot type and validates the returned action format | **Yes; it consumes quota** and does not move a robot |
| **Save** | Validates and saves the current organization's configuration; the gateway loads it automatically | Saving does not infer; an enabled model gets background checks |

Fill in the basic information first, then validate the YAML. The current validation endpoint also requires a name, protocol, API address and API model name. Validation does not mean the service is reachable; a passing connection test does not mean a real task will succeed.

The connection test uses a test image, zero state and an inspection instruction. If the service does not accept that observation, compare the returned error with the provider; do not treat a failed test as proof that the model cannot do the real task.

**Checks after enabling**: the gateway loads the configuration at startup and may call the model API for a health check at most once a minute while idle. If you only want to keep the configuration, turn off **Enable model** and save; the card and credential stay, and the background checks stop. Disabling is not a substitute for stopping a running task.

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
| YAML validation fails | Check indentation, `schema`, unknown fields, at least one `embodiments` entry, and whether the input and action space are supported by the robot. |
| Validation fails because name or address is missing | Complete **Basic information** first; the current validation request checks those required fields too. |
| `private API host is not permitted` | The address is internal; ask an administrator to allow the host. `localhost` refers to the Baigong server, not the user's computer. |
| Connection test returns HTTP 401 / 403 | Check the model service's API key and permissions; do not paste a Baigong client key. |
| Connection test returns HTTP 404 | Check the protocol and path, especially whether the OpenAI address includes the `/v1` the service requires. |
| `actions` JSON or action column count error | Check that the body is complete JSON and that the column count, rotation, gripper dimensions and `layout` agree. |
| Saved but not selected automatically | Confirm it is enabled, online, in the right model pool, allowed for the client, and compatible with this robot. |
| YAML validates but the run is wrong | The model card only describes the data format; it does not guarantee model capability. Check units, absolute/delta, coordinate frames, cameras and real task performance. |
| Unsure what `routing.skills` should contain | Start with `[]`, read the subtask skill labels from a plan, and add labels from real success rates; do not list every skill. |

Deleting removes the current organization's configuration; prefer disabling it when it is temporarily unused. Public models are still maintained by platform administrators, and custom models do not appear in the global **Existing backends** list.
