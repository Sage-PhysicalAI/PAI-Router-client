---
title: "自定义模型接入"
description: "接入组织自己的 OpenAI / Anthropic 模型，配置模型卡并通过 Baigong 调用。"
---

把你已有的机器人模型 API 接入 Baigong，再用同一套 MaaS-client 调用。模型与凭据只属于当前组织；你可以指定它执行任务，也可以让它参与自动选模。

先填写接口和模型卡，校验后检测连接。需要确认动作格式时，可进行一次推理测试。启用并保存后复制调用 ID。

## 1. 接入前准备 {#before-you-start}

准备以下信息，通常由模型服务的提供方给出：

- **模型接口**：OpenAI Chat Completions 或 Anthropic Messages 兼容的 HTTP(S) 地址、接口中的模型名、API Key（无需鉴权时留空）。
- **输入要求**：需要哪些相机、图像尺寸、状态字段及排列顺序。
- **动作格式**：每一步返回几列数字，各列含义、单位、坐标系、绝对或增量动作，以及控制频率。
- **物理维度**。关节输入或控制需要关节总数，夹爪输入或控制需要夹爪通道数。

接口必须能根据图像、机器人状态和指令返回**数值动作矩阵**。普通聊天模型仅支持 OpenAI / Anthropic 协议，并不代表它已具备机器人控制能力。如果服务的输入、输出与下文不同，需要模型提供方在服务前增加适配。

组织所有者、组织管理员和平台管理员可以添加、修改配置，普通成员可以查看。

## 2. 填写基本信息 {#basic-info}

打开 [模型页](https://pai-router.shlab.org.cn/models)，点击**接入自定义模型**。本页介绍自有动作接口的 OpenAI 和 Anthropic 兼容协议。Poke / RoboAPI、DreamLabs 和 Wall-X 请先选对应协议并核对预填配置。

| 字段 | 填什么 | 示例 |
| --- | --- | --- |
| 模型名称 | 控制台里显示的名称，可自定义 | 我的 FR3 抓取模型 |
| 接口协议 | 服务实际兼容的协议 | OpenAI 或 Anthropic |
| 接口中的模型名 | 模型 API 的 `model` 参数，不能随意起名 | `my-fr3-policy` |
| API 地址 | Baigong 服务器能访问的接口地址 | `https://policy.example.com/v1` |
| API Key | **模型提供方的 Key**；不是 Baigong 客户端 Key | 无需鉴权时留空 |
| 模型卡 YAML | 按服务的输入输出填写 | 见[单臂和双臂示例](#model-card) |
| 启用模型 | 是否供本组织调用与选模 | 暂时不用时关闭，保留配置 |

**接口地址的拼接规则：**

| 协议 | 填写地址 | 实际请求地址 |
| --- | --- | --- |
| OpenAI | `https://policy.example.com/v1` | `https://policy.example.com/v1/chat/completions` |
| OpenAI | `https://policy.example.com/v1/chat/completions` | 保持不变 |
| Anthropic | `https://policy.example.com` 或 `https://policy.example.com/v1` | `https://policy.example.com/v1/messages` |
| Anthropic | `https://policy.example.com/v1/messages` | 保持不变 |

OpenAI 不会自动补 `/v1`，请按服务实际地址填写。地址不能包含用户名、密码、查询参数或片段。默认允许公网 HTTP(S)；访问内网服务需平台管理员允许该主机。

保存后的 API Key 加密存储且不会回显，调用模型时由服务端解密。编辑时留空保留原值；填写新值会替换；勾选「清除已保存的 API Key」后，保存会移除凭据。

## 3. 模型卡 YAML 怎么写 {#model-card}

模型卡描述服务能接收哪些输入、返回哪些动作。机型卡记录设备能力。不同机型只要相机、状态、动作和维度均符合要求，就能使用同一条已授权路由。握手时，网关会核对驱动声明的能力。坐标转换由驱动负责。

在 `io` 中描述机器人侧的数据，用 `adapter` 描述与模型原生格式之间的转换。自定义卡不接受 `embodiments`、`verification` 或 `support_embodieds`。旧卡请按新格式重新填写。

### 单臂末端位姿控制

以 FR3 为例，服务读取一张名为 `image` 的腕部图像。状态和动作每行都有 8 个值，按 `[x, y, z, qx, qy, qz, qw, gripper]` 排列。位置使用机器人基座坐标系，单位为米。四元数按 `xyzw` 排列。夹爪从 0（闭合）到 1（张开）。每次调用返回一步绝对目标。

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

### 双臂关节控制与原图输入

以两条六轴臂的 `lab_dual` 为例，12 个活动关节先左后右，每条臂从基座排到法兰。夹爪独立上报，同样先左后右。驱动负责关节方向和零位转换。下面假设服务直接读取同名相机，状态与动作每行 14 列，顺序为 `[L1…L6, R1…R6, 左夹爪, 右夹爪]`。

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

### 字段说明

| 字段 | 填写方法 |
| --- | --- |
| `id` | 模型卡标识。长度为 1 至 64 个字符，可用字母、数字、点、下划线或连字符，首字符为字母或数字。调用模型时复制保存后生成的路由 ID。 |
| `io.images` | 每个必需视角占一项。固定尺寸按 `[高, 宽]` 填写，各视角可不同。要保留原图，请将**所有视角**均设为 `size: any`。每张图高 × 宽最多 1,166,400 像素。1280 × 720 可以直接发送，1920 × 1080 需要先缩小。 |
| `adapter.images` | 将相机角色映射到模型接收的字段名。同名可省略。 |
| `io.state` | 按输入顺序列出各段，每段写 `field` 和 `dim`。传感器段改用 `field: sensor`、`sensor` 和 `channel`。 |
| `io.action.space` 和 `io.action.layout` | 选择机械臂动作空间，按输出顺序列出各段。实机目标每段写 `field`、`dim` 和 `mode: absolute`。模型控制夹爪时加上 `gripper` 段。`libero_osc` 配合 `normalized_delta` 仅用于 LIBERO 仿真。 |
| `dim` | 关节维度填机械臂关节总数。服务能处理任意关节数时，可将所有 `joint_pos` 和 `joint_vel` 段统一写成 `dim: any`。夹爪通道数仍需固定。单臂 `eef_pose` 为 7 维，双臂 `bimanual_eef_pose` 为 14 维。 |
| `io.pose_frame` | 可选的末端位姿[坐标系说明](../models/compatibility.md)，不参与匹配。仅当服务同时接收并返回末端位姿，且目标沿用输入坐标系时，可填 `same_as_input`。 |
| `io.horizon` 和 `io.control_hz` | 一次调用返回的动作步数和机器人每秒执行的步数。 |
| `adapter.state.fields` 和 `adapter.action.fields` | 分别配置模型输入和输出使用的旋转表示（`quat`、`rpy` 或 `axis_angle`）和夹爪 `range`（从闭合到张开）。 |
| `adapter.state.pad_to` | 服务要求固定长度时，在状态向量右侧补零到指定列数。 |
| `adapter.action.expected_width` | 服务实际返回的总列数，包含末尾的填充列。若输入补到 32 列、动作返回有效的 14 列，则省略该项。仅在动作也返回 32 列时填 32。 |

如果服务要求 `[L1…L6, 左夹爪, R1…R6, 右夹爪]`，在 `adapter.state` 和 `adapter.action` 下均写 `joint_layout: interleaved_grippers`。此格式要求左右臂关节数相同且固定，夹爪使用两个通道。

如果服务返回末端位姿增量，在 `adapter.action.fields.eef_pose` 中写 `mode: delta`。`delta_ref` 可选 `observation`（相对本次观测）或 `previous_row`（逐行累加）。按服务要求将 `translation_frame` 和 `rotation_compose` 分别设为 `base` 或 `tool`。网关需要当前位姿才能换算成绝对目标，逆运动学由机器人或驱动处理。

### 如何填写技能标签 {#routing-skills}

首次接入可保留 `routing.skills: []`，先指定路由试跑。用代表性任务验证模型能力后，按规划返回的标签填写，例如 `skills: [pick, place]`。编排器先检查权限、兼容性和可用性，再优先考虑技能匹配的模型。没有匹配标签时可以在其他合格候选中选择。

在客户端创建任务后，可以直接打印规划结果，无需额外再调用一次规划模型：

```python
# task 是现有 tasks.create_task(...) 返回的字典
models = {a["subtask_id"]: a["route"] for a in task["assignments"]}
for subtask in task["plan"]["subtasks"]:
    print(subtask["id"], subtask["goal"], subtask["skills"], models.get(subtask["id"]))
```

完成后按真实结果上报 `TaskClient.result(...)`，历史表现才会进入任务 memory。普通 `run_episode()` 调用不会自动形成这份任务上报；循环跑完、收到动作或达到最大步数，也不等于任务成功。成功应由仿真判定、传感器规则或人工确认。

平台规划优先使用 **87 个推荐技能 + 本次候选模型已声明的技能**，必要时也支持新标签。常见标签如 `pick`（抓取）、`place`（放置）、`push`（推）、`pull`（拉）、`press`（按压）、`insert`（插入）、`pour`（倾倒）、`wipe`（擦拭）、`fold`（折叠）。这些不是强制白名单。

**尽量照抄规划中已有标签的拼写**，使用小写或 `lower_snake_case`。不要把同一个动作重复写成 `Pick`、`pick_object`、`grab_item` 等多种名字，也不要为每件物体新建 `pick_red_cube` 一类标签；技能按标签匹配，细分过多会分散历史统计。不同物体或场景的成功率仍需结合具体任务判断，不能仅凭一个标签认定全部场景都适用。

## 4. 模型接口实际收发什么 {#http-contract}

这部分供模型服务开发者对接。Baigong 使用非流式请求，每次独立携带观测与指令，不保留聊天历史。自定义 HTTP 适配器不会自动实现厂商专有的会话、确认回执或额外的运动学变换。

### 请求中的观测

上面的 FR3 单臂示例会将以下 JSON 作为第一段用户文本发送。

```json
{
  "image": {"image": "image"},
  "state": [0.4, 0.0, 0.3, 0.0, 0.0, 0.0, 1.0, 1.0],
  "prompt": "拿起红色方块"
}
```

后面跟随一段 `Image: image` 文本及对应图像内容块。多相机按各自键名标识。图像为 base64 PNG，直接放在请求体中，不是可下载的外部 URL。

| 协议 | 请求结构 | 鉴权 |
| --- | --- | --- |
| OpenAI | `model`、`stream: false`、`messages`；用户 `content` 包含 `text` 与 `image_url`，图像 URL 为 `data:image/png;base64,...` | `Authorization: Bearer <模型 API Key>` |
| Anthropic | `model`、`max_tokens: 8192`、`system`、`messages`；用户 `content` 包含 `text` 与 `image`，图像使用 base64 `source` | `x-api-key: <模型 API Key>` 和 `anthropic-version: 2023-06-01` |

无 Key 时不发送对应鉴权头。Baigong 会提示模型返回动作 JSON；**模型卡 YAML 本身不会作为提示词发给服务**，因此服务必须事先知道所配置的状态和动作布局。

### 返回的动作

模型正文必须是一个完整 JSON 对象：

```json
{"actions": [[0.4, 0.0, 0.3, 0.0, 0.0, 0.0, 1.0, 1.0]]}
```

FR3 示例的 `horizon: 1` 对应一行 8 列。动作矩阵必须非空，每行宽度一致，所有数值均须有限。

OpenAI 将这段 JSON 放在 `choices[0].message.content` 字符串中；Anthropic 放在 `content` 数组的 `text` 块中。不要在 JSON 外加 Markdown 代码围栏或解释文字。也支持通过一个结构化工具结果返回同样的对象；Baigong 只读取数据，不执行工具。

若服务只返回描述性的回答、需要特殊参数，或使用另一套动作布局，仅填写 OpenAI / Anthropic 协议不足以接入，需要服务方调整适配。

## 5. 校验、检测与保存 {#validate-and-save}

填写基本信息后按以下步骤操作。

1. **校验模型卡**检查 YAML、字段维度和转换规则，不访问模型服务。
2. **检测连接**检查服务可达性，服务支持时还会核对模型访问权限。此操作不请求推理。
3. **单次推理测试**使用模拟的图像和状态调用一次厂商接口，检查返回动作。可能产生费用，不会驱动机器人。若服务不支持免推理检查，可使用这一步。
4. 打开**启用模型**并保存。模型仅供当前组织使用。

## 6. 用 MaaS-client 调用 {#client-usage}

保存后，打开模型卡，复制底部的 **客户端调用 ID**（`custom_...`）。Baigong 客户端仍使用本组织的 **Baigong API Key**，模型提供方的 Key 已在控制台保存，无需传给客户端。客户端 Key 也必须允许这个模型与机器人。

### 指定一个自定义模型

下面使用已配好驱动、相机、网关地址与 Baigong API Key 的 `robot.yaml`。机器人配置方法见 [机器人接入](robot-setup.md)。

```python
from vla_maas_robot import Robot

model_id = "custom_替换成控制台中的调用ID"
robot = Robot.from_config("robot.yaml")

with robot:
    robot.connect(model=model_id)
    result = robot.run_episode("拿起红色方块", max_steps=300, mode="dry_run")
    print(result)
```

`dry_run` 会请求模型，但不执行机器人动作；完成数据与动作检查后，再按 [安全与模式](../guides/safety.md) 配置执行方式。运行不同子任务时，可以用 `robot.use_model(model_id)` 切换模型，同一机器人对象会复用已有模型连接。

### 自动选择公共或自定义模型

在任务编排的创建请求中设置 `constraints.model_pool`：

| 值 | 候选范围 |
| --- | --- |
| `all`（默认） | 已授权的公共模型 + 本组织自定义模型 |
| `public` | 仅已授权的公共模型 |
| `custom` | 仅本组织自定义模型 |

`TaskClient.create_task()` 的 `constraints` 参数示例：

```python
constraints = {
    "model_pool": "custom",
    "allowed_models": ["custom_替换成控制台中的调用ID"],
}
```

将它传给现有任务流程的 `create_task(..., constraints=constraints)`；不限制具体模型时省略 `allowed_models`。模型池只影响自动选模，直接指定模型仍按调用 ID 执行。

候选模型必须先通过授权、机器人兼容性与在线可用性检查，再根据技能与历史表现选择。没有技能匹配项时只在可用候选内兜底；所选模型池中没有可用模型时，不会跨池调用其他模型。

## 7. 常见问题 {#troubleshooting}

| 现象 | 检查方法 |
| --- | --- |
| 找不到接入入口或不能编辑 | 确认当前组织与角色；成员可查看，所有者或管理员可修改。 |
| YAML 校验失败 | 检查缩进、`schema`、字段名、关节和夹爪维度以及各视角的分辨率模式。 |
| 名称、地址未填写而无法校验 | 先补齐「基本信息」，当前校验请求同时检查这些必填项。 |
| 提示 `private API host is not permitted` | 地址在内网，联系管理员允许该主机；`localhost` 指的是 Baigong 服务器，不是用户电脑。 |
| 检测返回 HTTP 401 / 403 | 确认模型服务的 API Key 与授权，不要误填 Baigong 客户端 Key。 |
| 检测返回 HTTP 404 | 核对协议与路径，尤其 OpenAI 地址是否包含服务要求的 `/v1`。 |
| 提示 `actions` JSON 或动作列数错误 | 核对返回正文是完整 JSON，且列数、旋转表示、夹爪维度与 `layout` 一致。 |
| 已保存却未进入选模候选 | 确认已启用、在线、模型池范围正确、客户端有权限，并兼容本次机器人。 |
| YAML 校验通过，运行结果却不对 | 模型卡只描述数据格式，不保证模型能力；核对数值单位、绝对/增量、坐标系、相机和真实任务表现。 |
| 不知道 `routing.skills` 写什么 | 先写 `[]`，查看规划返回的 subtask 技能标签，结合真实成功率逐步补充；不要填写全部技能。 |

删除会移除当前组织的配置；暂时不用时优先停用。公共模型仍由平台管理员维护，自定义模型不会出现在全局「已有后端」列表。
