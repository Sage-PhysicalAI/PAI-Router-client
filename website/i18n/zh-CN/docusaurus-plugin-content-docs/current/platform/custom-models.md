---
title: "自定义模型接入"
description: "接入组织自己的 OpenAI / Anthropic 模型，配置模型卡并通过 Baigong 调用。"
---

把你已有的机器人模型 API 接入 Baigong，再用同一套 MaaS-client 调用。模型与凭据只属于当前组织；你可以指定它执行任务，也可以让它参与自动选模。

**最短路径：填写接口 → 配置模型卡 → 校验 → 检测连接 → 保存 → 复制调用 ID。**

## 1. 接入前准备 {#before-you-start}

准备以下信息，通常由模型服务的提供方给出：

- **模型接口**：OpenAI Chat Completions 或 Anthropic Messages 兼容的 HTTP(S) 地址、接口中的模型名、API Key（无需鉴权时留空）。
- **输入要求**：需要哪些相机、图像尺寸、状态字段及排列顺序。
- **动作格式**：每一步返回几列数字，各列含义、单位、坐标系、绝对或增量动作，以及控制频率。
- **机器人型号**：模型实际支持哪种机器人，从平台已登记的型号中选择。

接口必须能根据图像、机器人状态和指令返回**数值动作矩阵**。普通聊天模型仅支持 OpenAI / Anthropic 协议，并不代表它已具备机器人控制能力。如果服务的输入、输出与下文不同，需要模型提供方在服务前增加适配。

由组织所有者、组织管理员或平台管理员添加和修改配置；普通组织成员可查看。尚未出现在机器人列表中的型号，需要平台管理员先登记。

## 2. 填写基本信息 {#basic-info}

打开 [模型页](https://baigong.shlab.org.cn/models)，点击 **接入自定义模型**。

| 字段 | 填什么 | 示例 |
| --- | --- | --- |
| 模型名称 | 控制台里显示的名称，可自定义 | 我的 FR3 抓取模型 |
| 接口协议 | 服务实际兼容的协议 | OpenAI 或 Anthropic |
| 接口中的模型名 | 模型 API 的 `model` 参数，不能随意起名 | `my-fr3-policy` |
| API 地址 | Baigong 服务器能访问的接口地址 | `https://policy.example.com/v1` |
| API Key | **模型提供方的 Key**；不是 Baigong 客户端 Key | 无需鉴权时留空 |
| 模型卡 YAML | 按下文示例填写模型自己的图像、状态和动作约定，直接粘贴文本 | 不提供平台模型卡模板下拉框 |
| 支持的机器人型号 | 只勾选模型确实支持的机器人 | Franka FR3 |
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

**模型卡是数据说明书**：告诉 Baigong 怎么把机器人的图像和状态交给模型，以及如何解释模型返回的动作。它不是模型权重，也不是机器人驱动配置。填写一项技能或机器人型号，不会让模型自动学会该能力。

切换到「模型卡 YAML」**直接粘贴文本**，不支持上传文件，也不提供平台模型卡模板列表。机器人勾选项与 YAML 的 `embodiments` 双向同步。先勾选机型会创建一份最小草稿，**不会自动生成图像、状态或动作配置**。

### 第一次接入，按这个顺序填写

1. **向模型服务方拿到输入和输出说明。** 至少确认相机角色与尺寸、状态向量的排列顺序、每行动作的列数和含义、单位、坐标系、绝对或增量动作。仅有 API 地址和 Key，还无法确定这些内容。
2. **复制下方示例到编辑区。** 它是一个假设的 FR3 接口示例，不是平台某个真实模型的配置。若你的模型不是这套格式，必须改完再用。
3. **填写身份和机型。** 将 `id`、`display_name` 改成你的模型；`embodiments` 使用页面显示的机型 ID，也可通过复选框同步。
4. **先对齐输入，再对齐输出。** `io.images` 写相机，`io.state` 写状态排列，`io.action.layout` 按返回矩阵的列顺序写动作；最后核对 `horizon` 和 `control_hz`。
5. **技能不确定时先留空。** 使用 `routing: {skills: []}`，先指定模型验证动作链路；之后按[技能填写方法](#routing-skills)逐步补充。
6. **先校验，再检测连接。** 校验不调用模型 API；检测会请求模型 API。字段不清楚时请服务方确认，不要用猜测的数据格式去控制机器人。

| 服务方告诉你的内容 | 应填写的位置 | 示例含义 |
| --- | --- | --- |
| 接收一张名为 `image` 的 224×224 腕部图像 | `io.images.wrist` | `wrist` 是客户端相机角色；`key: image` 是传给模型的字段名 |
| 状态是位置、四元数、夹爪共 8 个数 | `io.state` | `eef_pose` 的 `quat` 是 7 维，加上 `gripper` 1 维 |
| 每次返回 10 行，每行同样 8 个数，都是绝对目标 | `io.action.layout`、`io.horizon` | 动作列顺序与状态分别配置，不会自动推断相同 |
| 控制器每秒执行 30 步 | `io.control_hz` | 不是模型每秒请求次数 |

YAML 使用空格缩进，建议每层两个空格，不使用 Tab。`#` 后是注释；`[pick, place]` 是列表；字段名区分大小写。固定版本为 `schema: maas-model/1`。

### 完整示例：单臂末端位姿模型

下面假设服务控制 Franka FR3，读取一张 224 × 224 腕部图像，以及「末端位置 + 四元数 + 夹爪」8 维状态，返回同样排列的 8 列绝对动作，每秒执行 30 步。

**这是格式示例，不代表任意 FR3 模型都使用这套数据。** 图像尺寸、顺序、动作方式和频率都需与服务实际定义一致。

```yaml
schema: maas-model/1
id: my_fr3_policy
display_name: 我的 FR3 抓取模型
model_type: custom_policy

io:
  images:
    wrist:
      key: image             # 传给模型的图像键名
      size: [224, 224]        # [高, 宽]
  state_key: state           # 传给模型的状态键名
  state:
    - {field: eef_pose, rotation: quat}
    - {field: gripper, range: [0, 1]}
  prompt_key: prompt         # 传给模型的任务指令键名
  action:
    space: eef_pose
    layout:
      - {field: eef_pose, mode: absolute, rotation: quat}
      - {field: gripper, mode: absolute, range: [0, 1]}
  horizon: 10                # 一次预测的动作步数
  control_hz: 30             # 每秒执行的动作步数

embodiments:
  fr3: {status: experimental}

routing:
  skills: []                 # 不确定时先留空，验证后再添加技能
```

此示例中的状态和每行动作依次为：

```text
[x, y, z, qx, qy, qz, qw, gripper]
```

位置单位为米，四元数顺序为 `xyzw`；夹爪 `0` 表示闭合、`1` 表示张开。位姿应与客户端的机器人基座坐标系一致。若模型采用专用任务坐标系，需要先由服务适配或提供正确的坐标变换，不能只改字段名。

### 字段说明

| 字段 | 作用与填写要求 |
| --- | --- |
| `schema` | 必填，固定为 `maas-model/1`。 |
| `id` | 必填，模型卡自身的标识。1–64 位字母、数字、`.`、`_`、`-`，以字母或数字开头。**不是保存后生成的 `custom_...` 调用 ID**。 |
| `display_name` | 可选，模型卡显示名称。控制台卡片优先使用基本信息中的「模型名称」。 |
| `model_type` / `checkpoint` | 可选，模型类型与权重说明。不会代替基本信息中的 API 地址或 `model` 参数，也不会自动下载权重。 |
| `io.images` | 图像角色与模型键名的映射。`wrist` / `front` 等是客户端相机角色；`key` 是服务接收的键名；`size` 为 `[高, 宽]`。图像会按要求保持比例缩放并填充。 |
| `io.state` | 状态段列表，按顺序拼成一个向量。常用 `joint_pos`、`eef_pose`、`gripper`；实际可用字段取决于机器人。 |
| `io.state_key` / `prompt_key` | 状态与任务指令在模型输入中的键名；默认分别为 `state` / `prompt`。 |
| `io.state_dim` | 可选，状态向量零填充后的长度。只在模型需要固定填充维度时设置，不能小于实际状态宽度。 |
| `io.action.space` | 动作空间，如 `joint_pos`、`eef_pose`。必须被所选机器人支持。 |
| `io.action.layout` | 必填，按返回矩阵的列顺序描述动作段。每段明确 `field` 和 `mode`，夹爪段也要列出。 |
| `rotation` | 位姿中的旋转表示：`quat`（四元数 xyzw）、`axis_angle`（3 维旋转向量，弧度）或 `rpy`（3 维欧拉角，弧度）。状态与动作分别设置。 |
| `mode` | `absolute` 为绝对目标；`delta` 为增量。必须依据模型输出确定，不能混用。 |
| `range` | 夹爪在模型原生数据中的 `[闭合值, 张开值]`。Baigong 根据它与标准 `[0, 1]` 相互换算。 |
| `io.horizon` | 每次预测的动作步数；应与服务返回的动作块一致。 |
| `io.control_hz` | 机器人动作执行频率，不是 HTTP 请求频率。 |
| `embodiments` | 必填，至少一个平台已登记的机器人型号 ID。`experimental` 表示试验中；`verified` 表示已验证；`sim_only` 表示仅仿真。这些是声明，不替代兼容性校验。 |
| `routing.skills` | 可选，用于选模的技能标签。初次接入可写 `[]`；根据规划返回的标签与真实执行表现维护，详见下节。它不会直接改变模型的动作能力。 |
| `description`、`tags`、`training` | 可选说明信息，不影响接口鉴权。 |

增量动作还需明确参考对象：`delta_ref: observation` 表示每行相对本次观测，`previous_row` 表示逐行累加；末端位姿可用 `translation_frame: base / tool`、`rotation_compose: base / tool` 声明基座或工具参考方式。选择错误可能格式校验通过，但执行方向错误，应由模型提供方确认。

同一张卡支持多个机器人时，在 `embodiments` 下列出多个型号；某一型号需要不同格式时，可在该型号下用 `io` 覆盖公共设置。LIBERO 的 `libero_osc` 等专用格式需由服务方给出对应约定，不能直接作为真实机械臂动作使用。

### routing.skills 应该填写什么？ {#routing-skills}

**它表示“这个模型经验证擅长哪些动作”，不是要求用户先猜出一份完整技能清单。** 配置中写 `fold` 不会让只会抓取的模型学会折叠；也不要为了参与所有任务而把全部技能都填上。

首次接入可以保持空列表，或只填服务方已经验证过的能力：

```yaml
routing:
  skills: []
```

空列表表示“尚未声明技能”，不是“支持全部技能”。它不阻止你直接指定这个模型调用；自动选模时，若有其他可用模型声明了匹配技能，会优先在那些模型中评分。没有技能匹配项时，才在已通过权限、机型兼容和在线检查的候选中兜底。

**推荐按一次次实际执行来维护：**

1. 用任务编排规划 subtask，查看返回的 `skills` 标签。例如“拿起红色方块”可能是 `pick`，“放进篮子”可能是 `place`。
2. 用你的模型执行这些任务，记录机型、物体、环境、标签、成功/失败和耗时。任务目标和物体写在指令里，技能尽量复用简短动作名。
3. 在多个有代表性的样本中确认表现后，再手动添加标签。比如 `pick` 成功 8/10、`place` 成功 9/10，结合失败原因判断是否声明这两项；这些数字仅是示例，不是平台的自动准入阈值。
4. 后续发现某项能力不稳定，可以从 YAML 移除对应标签。成功率更新不会自动修改你的模型卡。

```yaml
# 已实际验证抓取和放置后，再修改为：
routing:
  skills: [pick, place]
```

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

按上面的 YAML，第一段用户文本是如下 JSON（数值仅为说明）：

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

这里仅展示一行以说明格式；上面的 `horizon: 10` 示例应返回 10 行，每行 8 列。所有数值必须有限，矩阵非空、各行等长；每列含义遵循 `io.action.layout`。

OpenAI 将这段 JSON 放在 `choices[0].message.content` 字符串中；Anthropic 放在 `content` 数组的 `text` 块中。不要在 JSON 外加 Markdown 代码围栏或解释文字。也支持通过一个结构化工具结果返回同样的对象；Baigong 只读取数据，不执行工具。

若服务只返回描述性的回答、需要特殊参数，或使用另一套动作布局，仅填写 OpenAI / Anthropic 协议不足以接入，需要服务方调整适配。

## 5. 校验、检测与保存 {#validate-and-save}

| 操作 | 实际检查什么 | 是否调用模型 API |
| --- | --- | --- |
| **校验模型卡** | YAML 结构、字段与机器人兼容性，并用测试数据检查格式转换 | 否 |
| **检测连接** | 按模型卡构造测试观测，对每个声明的机器人调用接口，校验返回动作格式 | **是，会消耗额度**，不执行机器人动作 |
| **保存** | 校验并保存当前组织的配置；网关自动加载 | 保存本身不推理；启用后会有后台检查 |

先填写基本信息，再校验 YAML。当前校验接口也要求名称、协议、API 地址和接口模型名齐全。校验结果不代表服务已连通；检测通过不代表真实任务成功。

检测使用测试图像、零状态与检查指令。若服务不接受这种观测，需根据返回错误与服务提供方核对，不能把检测失败直接视为真实任务能力不足。

**启用后的检查**：网关启动加载，以及空闲时每分钟最多一次的健康检查，可能调用模型 API。仅配置或暂时不用时，可以关闭「启用模型」后保存，保留模型卡和凭据，停止后续后台检查。停用不用于替代正在运行任务的停止操作。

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
| YAML 校验失败 | 检查缩进、`schema`、未知字段、至少一个 `embodiments`，以及输入和动作空间是否被机器人支持。 |
| 名称、地址未填写而无法校验 | 先补齐「基本信息」，当前校验请求同时检查这些必填项。 |
| 提示 `private API host is not permitted` | 地址在内网，联系管理员允许该主机；`localhost` 指的是 Baigong 服务器，不是用户电脑。 |
| 检测返回 HTTP 401 / 403 | 确认模型服务的 API Key 与授权，不要误填 Baigong 客户端 Key。 |
| 检测返回 HTTP 404 | 核对协议与路径，尤其 OpenAI 地址是否包含服务要求的 `/v1`。 |
| 提示 `actions` JSON 或动作列数错误 | 核对返回正文是完整 JSON，且列数、旋转表示、夹爪维度与 `layout` 一致。 |
| 已保存却未进入选模候选 | 确认已启用、在线、模型池范围正确、客户端有权限，并兼容本次机器人。 |
| YAML 校验通过，运行结果却不对 | 模型卡只描述数据格式，不保证模型能力；核对数值单位、绝对/增量、坐标系、相机和真实任务表现。 |
| 不知道 `routing.skills` 写什么 | 先写 `[]`，查看规划返回的 subtask 技能标签，结合真实成功率逐步补充；不要填写全部技能。 |

删除会移除当前组织的配置；暂时不用时优先停用。公共模型仍由平台管理员维护，自定义模型不会出现在全局「已有后端」列表。
