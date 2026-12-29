# G2 双机 API 使用手册

**R7 · 方案 A · 双机无外部信号 · 11 次独立执行请求 · 21 个动作块 · 1 份整轮 LeRobot v3 数据集**

> 适用版本检查　先做第 1 节的鉴权和预览。GET 模型卡必须含 `workflow_steps`（11 组）、`workflow_sessions`、`automatic_workflow_start: [3,4]` 和 `workflow_dataset_format=lerobot-v3-instructions/1`。缺少任一字段时请停止，联系管理员核对部署版本。不要删除会话字段再试。

执行前要求操作员在场，确认两机初始位姿、双臂与底盘路径、冰箱门活动范围和桌边并行避让空间，并能立即急停。任何异常都应停止发出新指令。关闭终端不能停止机器人。

- [双机流程图](01-workflow.svg) · [系统时序图](02-sequence.svg) · [英文短语和别名](instructions.csv)
- 新用户先读第 1、2、3 节。完整接口清单见第 8 节。第 9 节介绍回流与回放。
- 推荐使用随包 `g2.py`，Python 3.9+，无需额外依赖。只在 `run` 子命令中提交一次动作。其余命令均不驱动设备。
- 默认从开门开始。首条指令生成整轮 ID，随后两机的独立请求使用同一把 Key 自动关联。历史请求不能补录进新会话。以下流程使用同一把获授权的用户 Key。

### 先分清四个完成条件

| 要判断的事 | 应检查的证据 | 下一步 |
|---|---|---|
| 当前块动作成功 | `chunk.motion_end` 同时有 `status=succeeded` 和 `confirmed=true` | 继续读同一条流。该条指令里的后续块由 MaaS 自动执行。 |
| 当前块五路数据齐全 | `chunk.data_end`，每路计数大于 0、与实际接收一致、序号连续且 `missing=[]` | 按本次 run、机器人、块号和来源保存样本。 |
| 当前指令可结束 | 计划内每一块都通过前两项，`motion.end` 和 `stream.end` 都为 `finished`，`pending=[]`，整轮无失败，现场安全 | 由用户提交所需后继指令。单块上传仍在进行时可继续。 |
| 整轮数据可读取 | 两支都完成，查询得到 `workflow_status=ready`，11 条请求、21 个不同块和 21 条不同数据集地址，`missing_uploads=[]` | 确认新格式后按第 9 节下载 `workflow_dataset_uri`。 |

流程中有三种计数。目录的 13 条短语包含两条旧组合，整轮只用第 2.3 节的 11 条，每条覆盖一到多个动作块。查询、预览和回放不计入 11 次执行。服务不会代替用户自动提交下一条 instruction。

### 现场操作的最短路径

1. 在解压目录里运行第 1 节的离线检查、模型卡、runner 和预览检查。拿不到模型卡或版本不符时暂停。
2. 第 2.2 节只选一种提交方式。在第 2.3 节逐行复制英文指令和机器人名。先完成 1–5，再分别执行 A1–A2 和 B1–B4。
3. 每次保留请求、响应头中的 `X-Run-Id` 和完整 NDJSON。首次记下 `workflow_session_id` 和 `workflow_s3_path`，此后每条响应都应相同。没有整轮 ID、ID 改变、数据异常或执行异常时，暂停并按第 10 节排查。
4. 两支结束后只读查询整轮状态，见第 2.4 节。已关闭的响应流不会自动补发上传结果。

## 01　连接、鉴权与无运动预览

API Key 由管理员私下提供。只在当前终端设置环境变量，避免写入代码、截图、日志或共享文档。下列命令均不会下发动作。

### 在 Bash 或 PowerShell 中选择一种

```
# Bash
read -rs -p "WetLab API Key: " VLA_MAAS_API_KEY
export VLA_MAAS_API_KEY
echo
```

```
# PowerShell
$secret = Read-Host "WetLab API Key" -AsSecureString
$env:VLA_MAAS_API_KEY = [Net.NetworkCredential]::new("", $secret).Password
```

### 验证账号、设备和动作目录

```
python g2.py check sample.ndjson  # offline
python g2.py runners
python g2.py catalog
python g2.py plan "Open the fridge door"
```

在线 runner 列表应包含 `proteinlab-1` 和所需机器人。检查 `confirmed_actions`、`chunk_recording`、`telemetry` 为 true。`pending_commands=0` 只代表没有待处理命令，仍需现场检查。

`g2.py catalog` 只显示指令目录。另用下方 GET 查看完整模型卡，确认 `routing=mapping`、`inference=false` 和本页开头的会话字段。当前服务按目录匹配英文指令及别名，不调用生成式模型。普通 MaaS Key 可能返回 403，需要已获 WetLab 授权的 Key。

PowerShell 查看模型卡可用以下只读命令。

```powershell
$Model = "https://baigong.shlab.org.cn/v1/wet-lab-actions/models/sagevla-a2-g2"
$Headers = @{Authorization = "Api-Key $env:VLA_MAAS_API_KEY"}
$Card = Invoke-RestMethod -Uri $Model -Headers $Headers
$Card | Select-Object routing,inference,automatic_workflow_start,workflow_sessions
$Card.workflow_steps.Count  # 11
```

### HTTPS 示例 · Bash

```
BASE=https://baigong.shlab.org.cn/v1
MODEL="$BASE/wet-lab-actions/models/sagevla-a2-g2"
AUTH="Authorization: Api-Key $VLA_MAAS_API_KEY"

curl -fsS -H "$AUTH" "$MODEL"
curl -fsS -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"instruction":"Open the fridge door"}' "$MODEL/plan"
```

预览请求只传 `instruction`，长度为 1–256 字符。服务返回如下 JSON。

```
{"action_chunk_indices":[3,4]}
```

> 核对指令、动作顺序和目标机器。预览不会锁定机器人，也不验证实际位置。预览成功不代表现场已具备执行条件。

## 02　用一个会话完成 11 次请求

### 2.1 默认自动关联

从 `Open the fridge door`（#3、#4）开始，同一把 Key 的 11 条请求都只传 `instruction` 和 `embodiment`。服务端自动生成会话 ID。记录第一条响应的 `workflow_session_id`，后续可用它查询回流。两个终端都使用同一把 Key，分支内依次调用。不要同时用同一个 Key 开两轮自动流程。

正常完成两支后，下一次开门会生成新 ID。未完成时重复开门、重复动作或跳步会被拒绝。网络重试须复用原幂等键。服务端能区分不同 Key，不能区分共用同一把 Key 的不同操作员。

也可选择显式模式。用 `python g2.py new-session` 生成一个小写 UUIDv4。从第 1 条起，每次都传同一 `workflow_session_id`，命令行加 `--session <UUID>`。同轮不要混用两种模式。自动关联按租户和 Key 查找最近一次自动开门记录。此前从未自动开组时，遗漏开门可能生成一个不归组的独立请求。已有自动开组记录时，省略 ID 的非开门指令仍会尝试归到最近一轮，不能据此重开或补做某个块。

### 各种 ID 和路径分别管什么

| 名称 | 范围 | 用法 |
|---|---|---|
| `workflow_session_id` | 整轮 1 个 UUID | 同一租户、同一 Key 查询整轮。自动模式由首条开门响应给出。 |
| `Idempotency-Key` | 11 个新操作分别使用 11 个不同值 | 只在核对过的同一次操作重试时复用原值。 |
| `run_id`、`session_id` | 每条请求一个 run，通常形如 `wlr_…` | 状态、轨迹回放、该次请求的 `s3_path` 与 `manifest_uri`。 |
| `block`、`node_id` | 本轮 21 个动作块 | 将反馈和五路原始样本与 `recordings` 中的数据集对应。 |
| `workflow_s3_path`、`workflow_manifest_uri` | 整轮共用 | 整轮根目录及其 `meta/info.json`。 |
| `workflow_dataset_uri`、`workflow_dataset_format` | R7 新会话 | 前者等于 `workflow_s3_path`，后者为 `lerobot-v3-instructions/1`。 |

录制进程可常驻复用。每块单独开始、确认、封存，后台逐块上传。两次请求之间不保证连续录像。第 3 节说明机器人反馈，第 9 节说明回流。

### 2.2 单次真机提交示例

以下 Python 和 curl 二选一。每次只提交当前指令。**开门会连续执行 #3 和 #4**，中间无需再次请求。确认安全后，Python 客户端会要求输入 `RUN g203`。请求体、幂等键和原始 NDJSON 文件保存在当前目录的 `records/`。

```bash
python g2.py run "Open the fridge door" --robot g203
```

等价的 HTTPS 请求如下。沿用第 1 节 Bash 环境，替换指令和机器人，确认上一条成功后再提交下一步。直接调用 curl 没有人工确认提示，会立即执行。

```bash
KEY=$(python -c 'import uuid; print(uuid.uuid4())')
printf '%s\n' "$KEY" > "$KEY.key"
BODY=$(python -c 'import json,sys; print(json.dumps(dict(instruction=sys.argv[1],embodiment=sys.argv[2])))' "Open the fridge door" "g203")
curl --no-buffer -sS -D "$KEY.headers" \
  -H "$AUTH" -H 'Content-Type: application/json' \
  -H 'Accept: application/x-ndjson' -H "Idempotency-Key: $KEY" \
  --data "$BODY" "$MODEL/runs" | tee "$KEY.ndjson"
# 先确认 HTTP 200 和 X-Run-Id，再校验数据
python g2.py check "$KEY.ndjson"
```

| 字段 | 要求 |
|---|---|
| `instruction` | JSON 字符串，必填，使用下表短语。 |
| `embodiment` | JSON 字符串，必填，g202 或 g203。 |
| `workflow_session_id` | JSON 字符串，可选。省略时从开门自动建组。显式传入时每条请求共用同一个值。小写 UUIDv4。不可传给 /plan。 |
| `Idempotency-Key` | HTTP 请求头。每条新指令用一个新 UUID。原操作重试保留原键、会话、正文和路径。 |

### 2.3 双机顺序

| 步骤 | 机器人 | instruction | 动作块 | 等待完成的步骤 |
|---|---|---|---|---|
| 1 | g203 | Open the fridge door | 3, 4 | 现场确认初始状态 |
| 2 | g203 | Pick up the item from the fridge | 5, 6, 7 | 1 |
| 3 | g203 | Close the fridge door | 8 | 2 |
| 4 | g203 | Move from the fridge to the table | 9 | 3 |
| 5 | g203 | Place the item on the table | 10, 11, 12 | 4 |
| A1 | g203 | Return from the table to the fridge | 19 | 5 |
| A2 | g203 | Reset robot 3's arm | 20 | A1 |
| B1 | g202 | Pick up the item from the table | 13, 14, 15, 16 | 5 |
| B2 | g202 | Move from the table to the workstation | 17 | B1 |
| B3 | g202 | Place the item at the workstation | 21, 22, 23 | B2 |
| B4 | g202 | Return from the workstation to the table | 25 | B3 |

步骤 5 数据收齐后，现场确认可并行，再在两个终端分别进行 A、B 两支，分支内严格按顺序调用。B3 不必等待 A2。两支都完成后才能收齐整轮数据。请按第 3 节检查每条响应。不要在此会话里使用 [19,20] 或 [13–17] 组合短语。服务拒绝越序、重复、失败会话的后续动作。现场位置与安全条件须由操作员核实。

### 2.4 获取统一路径

每条响应的 `run.started` 和 `stream.end` 均带整轮地址。原 `session_id`、`s3_path` 和 `manifest_uri` 仍只表示本次请求。下例为最后一条 `stream.end` 的字段节选，地址和计数为示意。

```json
{
  "type": "stream.end",
  "status": "finished",
  "pending": [],
  "workflow_session_id": "bca35011-c420-4e17-ade8-51c67265fc61",
  "workflow_s3_path": "s3://example/root/20261228/session=wfs_example/",
  "workflow_manifest_uri": "s3://example/root/20261228/session=wfs_example/meta/info.json",
  "workflow_dataset_format": "lerobot-v3-instructions/1",
  "workflow_dataset_uri": "s3://example/root/20261228/session=wfs_example/",
  "workflow_status": "uploading",
  "workflow_uploaded_blocks": 20
}
```

**整轮地址从开门时即可保存，等 `workflow_status=ready` 再读取。** 同轮的下一条指令不需要等上一块上传完。#25 可能早于 #20 完成，必须检查两个分支。若流结束时仍在上传或发布，用以下只读接口继续查询。

```bash
# 将示例 ID 换成第一条响应中保存的 workflow_session_id
WF=bca35011-c420-4e17-ade8-51c67265fc61
python g2.py workflow "$WF" --wait 300 > workflow.json
# 或单次查询
curl -fsS -H "$AUTH" "$MODEL/workflow-sessions/$WF"
```

| workflow_status | 含义及处理 |
|---|---|
| collecting | 尚有指令未完成。检查 requests 中每条任务的状态和两支进度。 |
| uploading | 21 块执行完成。missing_uploads 列出未成功上报的块。 |
| publishing | 回流已齐，正在合并帧表和视频、校验并发布数据集，或等待重试。 |
| ready | 整轮发布完成。新会话的 11 个 episode 已就绪。S3 的 meta/info.json 最后写入并校验，包含 11 个 requests、21 个 recordings 和 21 条 datasets 路径。 |
| failed | 某个动作或回流异常。停止提交，记录 ID，交管理员排查。 |

查询使用原 Key。未创建的 ID 或其他调用者的 ID 返回 404。CLI 每 3 秒查询，退出码 0 表示整轮就绪，2 表示待完成，1 表示失败。可继续只读查询。索引中的 `recordings` 按动作编号排序，每项含 `block / robot / run_id / node_id / dataset_uri`。各块原文件保留。新会话另提供一份整轮数据集，第 9 节给出下载命令。不要把用户 API Key 交给 S3 工具。

PowerShell 可用 `$WF = "<实际的 workflow_session_id>"` 后运行 `python g2.py workflow $WF --wait 300`。等待超时只结束本地查询。切勿重新提交 #25。

## 03　什么时候可以发下一条指令？

客户端按换行读取 NDJSON。一次 HTTP 请求只有一条响应流，流内包含多个动作块。不要把 HTTP 200、夹爪闭合或者单个块结束当作整条指令结束。

### 机器人如何反馈

1. MaaS 校验权限、幂等键、动作与机器人映射、前置步骤和占用状态，通过 WebSocket 将命令发送给边缘 runner。HTTP 200 与 `X-Run-Id` 只表明本次调用已有可读的任务流。
2. 每个动作块先发 `recorder.start`，等相应机器人的录制器就绪再下发动作。G203 从 #3 开始采集，G202 在自己第一个块 #13 前开始采集。
3. 夹爪通过 HTTP 返回控制结果并校验手臂、目标开度与确认状态。#7、#15 允许到位或稳定。导航、机械臂等应用走 MQTT，runner 匹配当前执行与机器人任务身份，检查成功终态。仅收到任务、运行中、其他任务的成功报文都不够。完成反馈不能证明已抓到物体或最终位姿完全一致。
4. 收到成功反馈后，MaaS 请求 `recorder.finish`。正常封存后本块成功，同一条指令可继续下一块。原始数据回传与后续动作可以交错。请按事件类型和块号处理，避免把事件表当成固定的逐行顺序。
5. 独立指令按机器人占用。服务端在 run 正常结束时释放占用，校验下一步的前置 run 已 `finished`。服务端不等客户端确认读完最后一行。为避免遗漏数据，客户端按下文的完整响应条件推进。故障保护见第 10 节。

### 响应事件

| type | 用户端的处理方式 |
| --- | --- |
| run.started | 保存 run_id、指令、机器人及 action_chunk_indices，核对 workflow_session_id、workflow_s3_path 和 workflow_manifest_uri。 |
| chunk.started | 标记 block、robot 与 node_id，初始化该块五路计数器。 |
| chunk.motion_end | 块动作完成。必须同时检查 status=succeeded、confirmed=true。 |
| sample | 一条状态采样。按 block、source、seq 归档，保留原始 data。 |
| chunk.warning | 立即暂停提交后续请求，尽快现场核实。仅在确认安全后继续。当前指令内的其他动作仍可能自动执行。 |
| chunk.data_end | 核对 counts 与实收条数一致，五路均有值，missing=[]。 |
| motion.end | 全请求动作终态。数据仍可能在传输，继续读流。 |
| stream.end | 检查 status、pending、pause_recommended、warnings 和 S3 地址。出现预警时，即使 finished 也先暂停并现场检查。 |
| heartbeat | 保持连接的事件，不代表动作完成。 |

### 单块 #25 成功响应节选 · 此处只展示本次请求字段，整轮字段见第 2.4 节

```
{"type":"chunk.motion_end","block":25,"node_id":"g202_station_to_desk",
 "robot":"g202","status":"succeeded","confirmed":true}
{"type":"chunk.data_end","block":25,"node_id":"g202_station_to_desk",
 "robot":"g202","counts":{"joints":124,"base_pose":124,
 "curr_pose_hd":25,"end_effector":62,"motion_control_status":25},
 "missing":[]}
{"type":"stream.end","status":"finished","session_id":"wlr_EXAMPLE",
 "s3_path":"s3://example-bucket/maas-backflow/YYYYMMDD/session=wlr_EXAMPLE/",
 "manifest_uri":"s3://example-bucket/maas-backflow/YYYYMMDD/session=wlr_EXAMPLE/meta/info.json",
 "pending":[],"uploads":{"g202_station_to_desk":"pending"}}
```

为便于阅读做了换行，已替换 ID 和地址。线上每条事件单独占一行。动作、样本与数据结束可能交错，请按字段判断。

### 运动控制预警

看到 `chunk.warning` 或 `stream.end.pause_recommended=true`，立即暂停提交后续指令并尽快现场检查。确认人员、设备、负载及运动路径均安全后再继续。有危险时按现场规程急停。提示本身不会制动或锁定机器人。同一请求内排定的后续块及并行请求仍可能继续。请持续读取响应，保留原始数据。

G2 执行流及轨迹回放在收到触发预警的 `sample` 后，按每个动作块、每种预警各提示一次。仍会保留每帧的原始 JSON。告警到达时间取决于录制回传，可能晚于动作确认。`stream.end.warnings` 汇总本次预警，正常时不添加字段。以下为事件节选。

```json
{"type":"chunk.warning","robot":"g202","block":22,"source":"motion_control_status","seq":3,"error_code":2,"error_msg":"|| collision imminent","code":"collision_imminent","pause_recommended":true}
```

`error_msg` 包含 `collision imminent` 时提示碰撞风险。仅见代码 2 时提示通用运动控制预警，不能据此认定实际接触。其他异常仍需核查原始数据。使用新版 g2.py 时终端也会通过标准错误输出提示，check 兼容旧的原始 NDJSON。自动化调用者应检查预警字段，不能只看 HTTP 状态或程序退出码。新版 Python SDK 的 `on_event` 支持接收实时事件，`result.pause_recommended` 及 `result.warnings` 用于查询本次提示。

> 下一条请求的条件　每个块都确认成功且数据完整，motion.end 与 stream.end 均为 finished，pending 为空，现场状态允许。uploads 仍为 pending 表示后台上传未结束，不阻塞下一条指令。

任务进入终态后，若已开始的块仍有数据未到，当前版本最多再等待约 180 秒。超时可能得到非空 `pending`。此时先按第 9 节回放核查。即使 `status=finished`，也不能把缺失的样本当成已收到。

## 04　解析五路原始 JSON 数据

五路采样频率不同。使用各路原始时间戳对齐，不能按数组下标强行配对。每块、每路的 seq 分别从 0 起连续递增。

| source | data 中的主要字段 |
| --- | --- |
| joints | wall_time 与 joints。后者含 timestamp_ns、names、positions、velocities、modes、error_codes。实测为 22 个关节。 |
| base_pose | wall_time、map_base_link、odom_base_link、left_ee、right_ee。检查坐标系和实际可用字段。 |
| curr_pose_hd | wall_time、pose。位姿字段可含 x、y、z、qx、qy、qz、qw、yaw。定位采样与独立地图文件分别检查。 |
| end_effector | wall_time、end_state。左右末端状态见 left_end_state 和 right_end_state，各自可含 end_states。 |
| motion_control_status | wall_time、status。可含 control_mode、error_code、error_msg、twists、wrenches、collision_pairs 等。 |

### 采样事件示例 · 数值已简化

```
{"type":"sample","block":25,"node_id":"g202_station_to_desk",
 "robot":"g202","source":"curr_pose_hd","seq":0,
 "data":{"wall_time":1798191503.893,"pose":{
   "x":-0.0038,"y":0.0088,"z":0.0014,
   "qx":0.00002,"qy":-0.00022,"qz":0.00094,"qw":0.99999,
   "yaw":0.00187}}}
```

### 在本地按块读取，不重新执行

```
import json
from collections import defaultdict
rows = defaultdict(list)
with open("sample.ndjson", encoding="utf-8") as f:
    for line in f:
        event = json.loads(line)
        if event["type"] == "sample":
            key = (event["robot"], event["block"], event["source"])
            rows[key].append(event["data"])
for key, samples in rows.items():
    print(key, len(samples))
```

将模拟样例 sample.ndjson 替换为实测文件名。示例只负责分组，使用 g2.py check 验证终态、计数和顺序。 随包 `sample.ndjson` 是单次请求的离线模拟样本，仅演示五路计数与终态校验，不含整轮发布信息。

## 05　英文指令与动作块目录

整轮只用下表 11 行。整句匹配时忽略大小写、多余空格及句尾英文句点、叹号。别名可单独使用，不要用斜杠拼接。下表列出两支各自的顺序，依赖关系见第 2.3 节。

| 机器 | instruction | 动作块 | 可接受的别名 |
| --- | --- | --- | --- |
| g203 | Open the fridge door | 3, 4 | Open the refrigerator door / Open the refrigerator / Open the fridge / Open fridge door / Open refrigerator door / 开冰箱门 / 打开冰箱门 |
| g203 | Pick up the item from the fridge | 5, 6, 7 | Pick up the item from the refrigerator / Take the item out of the fridge / 在冰箱里取物 |
| g203 | Close the fridge door | 8 | Close the refrigerator door / Close the refrigerator / Close the fridge / Close fridge door / Close refrigerator door / 关冰箱门 |
| g203 | Move from the fridge to the table | 9 | Move from the refrigerator to the table / Move from the fridge to the desk / 从冰箱到桌子 |
| g203 | Place the item on the table | 10, 11, 12 | Put the item on the table / Place the item on the desk / 放到桌上 |
| g203 | Return from the table to the fridge | 19 | Move from the table to the fridge / Return from the desk to the fridge / 从桌子回冰箱 |
| g203 | Reset robot 3's arm | 20 | Reset the arm of robot 3 / Reset robot 3 / 三号机复位 |
| g202 | Pick up the item from the table | 13, 14, 15, 16 | Pick up the item from the desk / 在桌上取物 |
| g202 | Move from the table to the workstation | 17 | Move from the desk to the workstation / 从桌子到工位 |
| g202 | Place the item at the workstation | 21, 22, 23 | Place the item on the workstation / 放到工位 |
| g202 | Return from the workstation to the table | 25 | Move from the workstation to the table / Return from the workstation to the desk / 从工位回桌子 |

### 目录中另外两条历史组合

以下两行仅用于识别旧记录。`/plan` 能映射这些短语，R7 的 11 步整轮会话拒绝提交它们。自动模式与显式模式均用上表的拆分指令。

| 机器 | instruction | 动作块 | 可接受的别名 |
| --- | --- | --- | --- |
| g203 | Return from the table to the fridge and reset the arm | 19, 20 | Return to the fridge and reset robot 3's arm |
| g202 | Pick up the item from the table and move to the workstation | 13, 14, 15, 16, 17 | Pick up the item from the desk and move to the workstation |

机器字段即 `embodiment`。随包 `instructions.csv` 保留模型卡目录的 13 条映射。流程图的并行段请读“整轮模式”两组拆分指令。

![完整动作与并行分支](01-workflow.svg)

## 06　按动作编号调用

> 以下第 6、7 节为其他创建入口，不参与 11 条指令的会话。不要同时调用。

`POST /v1/wet-lab-actions/runs` 直接启动真机。通常优先使用第 2 节的模型入口。此入口需要 runner，成功受理返回 HTTP 201 JSON 快照，通过 events 或 logs 查询，不返回五路原始流。

```
{"runner":"proteinlab-1","blocks":[3,4]}
{"runner":"proteinlab-1","instruction":"Open the fridge door"}
```

以上两行各是一份 JSON，请选择其一。可选 model 只能为 sagevla-a2-g2。blocks 允许单个有效编号或目录中已批准的 1–5 块序列。单发 #4 不会补做 #3。

| # | 机器人 | 物理动作 | node_id | 类型 / 确认 |
| --- | --- | --- | --- | --- |
| 3 | g203 | 闭合左夹爪 | g203_gripper_4 | target |
| 4 | g203 | 打开冰箱门 | g203_open_fridge | 应用反馈 |
| 5 | g203 | 张开左夹爪 45% | g203_gripper_3 | target |
| 6 | g203 | 伸入冰箱 | g203_fridge_pick | 应用反馈 |
| 7 | g203 | 闭合左夹爪 | g203_gripper_2 | target_or_stable |
| 8 | g203 | 撤臂、关门及复位 | g203_close_fridge | 应用反馈 |
| 9 | g203 | 冰箱到桌边 | g203_fridge_to_desk | 应用反馈 |
| 10 | g203 | 桌面放置 | g203_desk_place | 应用反馈 |
| 11 | g203 | 全开左夹爪 | g203_gripper_1 | target |
| 12 | g203 | 桌面推送 | g203_desk_place_push | 应用反馈 |
| 13 | g202 | 全开左夹爪 | g202_gripper_3 | target |
| 14 | g202 | 桌面取物定位 | g202_desk_pick_up001 | 应用反馈 |
| 15 | g202 | 闭合左夹爪 | g202_gripper_2 | target_or_stable |
| 16 | g202 | 取物后撤臂 | g202_desk_pick_up002 | 应用反馈 |
| 17 | g202 | 桌边到工位 | g202_desk_to_station | 应用反馈 |
| 19 | g203 | 返回冰箱 | g203_desk_to_fridge | 应用反馈 |
| 20 | g203 | 机械臂复位 | g203_reset | 应用反馈 |
| 21 | g202 | 工位放置 | g202_station_place001 | 应用反馈 |
| 22 | g202 | 全开左夹爪 | g202_gripper_1 | target |
| 23 | g202 | 撤臂复位 | g202_station_place002 | 应用反馈 |
| 25 | g202 | 工位返回桌边 | g202_station_to_desk | 应用反馈 |

应用按本次执行 ID 匹配终态。target 检查到位，target_or_stable 允许达到目标或稳定。#1、#2、#18、#24、#26 是控制节点，不接受动作调用。

## 07　一次提交整条工作流

如需 MaaS 自行调度后续动作，可改用一次提交的工作流入口。此入口在运行时占用两台机器人，整条工作流使用一个 run，通过状态和事件查询。第 2 节的独立请求也有统一索引，并可逐块收到五路原始数据。每轮只选择一种入口。

| 工作流名称 | 执行范围与信号 |
| --- | --- |
| full_flow_no_signal | 21 个物理动作块，包含双机并行。不等待、不发送外部信号。 |
| full_flow | 等待 DemoStart 开始，#17 后等待 FeedingReady。#23 后发出 FeedingDone，再执行 #25。 |
| full_flow_no_rail | 不含工位放置 #21–23。#17 后延时 15 秒再返回，不等待外部信号。 |

### 创建工作流 · 会触发真机

```
POST /v1/wet-lab-workflows/full_flow_no_signal/runs
Authorization: Api-Key <API_KEY>
Idempotency-Key: <NEW_UUID>
Content-Type: application/json

{"runner":"proteinlab-1","robots":{"g202":"g202","g203":"g203"}}
```

返回 HTTP 201，保存 `run_id`，通过第 8 节接口查询。`robots` 省略时角色同名。指定 runner 即使用边缘执行。可选 `transport` 为 runner 或 direct，本部署使用 runner，不自行切换传输或交换机器人角色。

### 带信号工作流的放行与回调

仅限 full_flow，在现场设备就绪且获准放行时调用。先确认对应等待节点，再发送一次匹配信号。两个等待节点均无自动放行超时。

```
POST /v1/wet-lab-runs/{run_id}/signals
{"signal":"DemoStart","payload":{},"source":"api","correlationId":"start-1"}

POST /v1/wet-lab-runs/{run_id}/signals
{"signal":"FeedingReady","payload":{},"source":"api","correlationId":"feed-1"}
```

请求的 signal 必填。其余字段可选。HTTP 202 表示信号已接收。需要接收 FeedingDone 时，在创建工作流的 JSON 中设置获批的 `callback_url`。服务将向该地址 POST signal、payload、source、correlationId、runId 和 nodeId。未设置时只记录该信号。

> 不要为测试预先发送放行信号。取消和发信号都不是急停操作。出现危险先使用现场急停。

## 08　用户接口速查

基地址为 `https://baigong.shlab.org.cn/v1`。所有接口携带第 1 节的鉴权头。请求有 JSON 正文时设置 `Content-Type: application/json`。以下 M、W、R 为文档缩写，调用时展开。

```
M = /wet-lab-actions/models/sagevla-a2-g2
W = /wet-lab-workflows
R = /wet-lab-runs/{run_id}
```

| 方法 | 相对路径 | 输入、输出与用途 |
| --- | --- | --- |
| GET | M | 模型卡、指令目录、支持的动作块。 |
| POST | M/plan | 只预览。传 instruction，返回编号数组所在的 JSON 对象。 |
| POST | M/runs | 真机执行。传 instruction 和 embodiment，读取 NDJSON。 |
| GET | M/workflow-sessions/{workflow_session_id} | 查询整轮状态、缺失块、各块路径和统一发布地址。 |
| GET | R/trajectory | 用原调用者凭据，从头读取模型任务的轨迹流。 |
| GET | /wet-lab-actions | 动作目录，含可用块和指令映射。 |
| POST | /wet-lab-actions/runs | 真机执行。传 runner 和 blocks 或 instruction，见第 6 节。 |
| GET | W | 列出可用工作流。 |
| GET | W/runners | 查看 runner 在线状态、机器人和能力。 |
| GET | W/{name} | 查询某一工作流的节点与依赖。 |
| POST | W/{name}/runs | 创建工作流，参数见第 7 节。可触发真机。 |
| GET | R?wait=0 | 任务状态快照。wait 为最长等待秒数，范围 0–300。 |
| GET | R/logs?limit=500 | 读取日志。limit 范围 1–2000。 |
| GET | R/events | SSE 事件流。after 从 0 开始，只取大于该事件 ID 的记录。follow 默认为 true，设为 false 可读已有记录。limit 默认 200，每批 1–1000。 |
| POST | R/signals | 发送放行信号，可能触发运动。正文见第 7 节。 |
| POST | R/cancel?reason=... | 请求取消。原因放入 URL 查询参数并编码，无需请求体。现场核实停机状态。 |

状态、日志、事件、信号和取消也可用 `W/{name}/runs/{run_id}` 替换 R。回放使用短路径。

> 仅限 runner　WebSocket W/runners/connect、POST R/trajectory 和 POST R/recordings 用于执行与上报。操作员只读轨迹，请勿代替机器人提交反馈或录制结果。

## 09　回放轨迹并核实 S3 回流

沿用第 1 节的 Bash 环境，将 RID 换为响应头或 run.started 中的 run_id。以下全部为读取操作。

```
RID=wlr_EXAMPLE
R="$BASE/wet-lab-runs/$RID"
curl -fsS -H "$AUTH" "$R?wait=0"
curl -fsS -H "$AUTH" "$R/logs?limit=500"
curl -fsSN -H "$AUTH" -H 'Accept: text/event-stream' \
  "$R/events?after=0&follow=false&limit=1000" > "$RID.events"
python g2.py status "$RID"
python g2.py replay "$RID"
```

replay 适用于模型执行，从头回放到新的本地文件。不要直接拼接断线前的半份流。直接 HTTP 回放使用 GET R/trajectory，响应格式见第 3 节。

### 录制和回流分两路

常驻进程复用已初始化的采集资源，每块通过独立录制标识控制起止。动作反馈触发封存，实际采样边界包含录制准备和反馈处理的时间，不能视为精确到电机开始和停止的时刻。跨请求等待时间不保证有数据。两台机器人各录自己的块。

- 用户侧收到每块五路原始 JSON。每条样本保留来源、原始时间及内容，外层加上任务和序号信息。无需等待视频转码或读取 Parquet。
- 回流侧由边缘端取回录制文件，打包传输、转换为 LeRobot v3 数据集，上传视频、Parquet、元数据等，向 MaaS 上报该块结果。上传可与后续动作重叠。当前部署关闭了上传后的自动删除，原始录制不会因收到 `ready` 而自动清除。
- MaaS 汇总每次请求的记录。两条分支结束、21 个预期动作均成功且各块数据集 URI 有效且互不重复后，MaaS 后台按指令合并为 11 个 episode，依次发布数据文件、元数据及最终清单。在 `ready` 之前不要使用中间文件。

以下为路径层级示意。实际值以响应为准，客户端无需计算目录名。

```text
workflow_s3_path       s3://example/root/YYYYMMDD/session=wfs_…/
workflow_manifest_uri  s3://example/root/YYYYMMDD/session=wfs_…/meta/info.json
manifest_uri           s3://example/root/YYYYMMDD/session=wlr_…/meta/info.json
dataset_uri            s3://example/root/YYYYMMDD/session=wlr_…_g203_open_fridge/robots/g203/
```

### 下载并读取整轮 LeRobot v3 数据集

本节只涉及已录好的数据。使用该轮原 Key 查询会话，另行配置能读取目标前缀的 S3 账号和存储端点。下载到本轮独立目录，避免混入其他轮次的文件。历史会话的查询结果没有新格式字段时，改用 `recordings[].dataset_uri` 读取各块。请以会话本身的字段判断，模型卡只说明新建会话的格式。

```bash
# Bash，WF 为第 2.4 节保存的会话 ID。先按存储管理员提供的信息配置 AWS CLI。
set -e
python g2.py workflow "$WF" --wait 300 > "$WF.json"
ROOT=$(python - "$WF.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8-sig") as f:
    w = json.load(f)
if (w.get("workflow_status") != "ready" or
    w.get("workflow_dataset_format") != "lerobot-v3-instructions/1" or
    not w.get("workflow_dataset_uri") or
    w["workflow_dataset_uri"] != w["workflow_s3_path"]):
    raise SystemExit("No ready R7 dataset for this session")
print(w["workflow_dataset_uri"])
PY
)
aws s3 sync "$ROOT" "./$WF/"
```

如果已有整轮离线 ZIP，把内容解压到一个空目录即可。读取时将 `root` 指向直接包含以下三个子目录的目录。

```text
session=wfs_…/
├── data/chunk-000/file-000.parquet
├── meta/
│   ├── info.json
│   ├── stats.json
│   ├── tasks.parquet
│   ├── episodes/chunk-000/file-000.parquet
│   ├── action_chunks.parquet
│   └── workflow.json
└── videos/
    ├── observation.images.top_head/chunk-000/file-000.mp4
    ├── observation.images.hand_left/chunk-000/file-000.mp4
    └── observation.images.hand_right/chunk-000/file-000.mp4
```

整轮共 10 个文件。视频按相机区分，每个相机一个文件，episode 表记录视频偏移。新目录下无需再选 `robots/g202` 或 `robots/g203`。原始逐块数据集仍在各自地址，可以单独排错和重建。

| episode_index | 机器人 | instruction | action_id 顺序 |
|---:|---|---|---|
| 0 | G203 | Open the fridge door | 3 → 4 |
| 1 | G203 | Pick up the item from the fridge | 5 → 6 → 7 |
| 2 | G203 | Close the fridge door | 8 |
| 3 | G203 | Move from the fridge to the table | 9 |
| 4 | G203 | Place the item on the table | 10 → 11 → 12 |
| 5 | G202 | Pick up the item from the table | 13 → 14 → 15 → 16 |
| 6 | G202 | Move from the table to the workstation | 17 |
| 7 | G203 | Return from the table to the fridge | 19 |
| 8 | G203 | Reset robot 3's arm | 20 |
| 9 | G202 | Place the item at the workstation | 21 → 22 → 23 |
| 10 | G202 | Return from the workstation to the table | 25 |

此表给出数据排列顺序。**现场的提交顺序和并行条件遵循第 2.3 节。** #12 后两支可以并行，episode 7 可能早于 episode 6 结束。#18 和 #24 无真机动作块。每次实际的指令、机器人、run 和动作列表见 `meta/workflow.json` 的 `episodes`。

用已安装 `lerobot==0.4.4`、PyAV、PyArrow 的独立 Python 环境运行下例。将代码保存为 `read_g2.py` 后执行 `python read_g2.py "./$WF"`，也可传离线解压目录。该脚本只读取本地数据。

```python
import sys
from pathlib import Path
import pyarrow.parquet as pq
from lerobot.datasets.lerobot_dataset import LeRobotDataset

root = Path(sys.argv[1]).resolve()
ds = LeRobotDataset("local/g2-workflow", root=root, video_backend="pyav")
rows = pq.read_table(root / "meta/action_chunks.parquet").to_pylist()
assert ds.num_episodes == 11 and len(rows) == 21
for r in rows:
    lo, hi = r["dataset_from_index"], r["dataset_to_index"]
    for i in (lo, hi - 1):
        frame = ds[i]
        assert int(frame["episode_index"]) == r["episode_index"]
        assert int(frame["action_id"]) == r["action_id"]
        assert int(frame["robot_id"]) == int(r["robot"][1:])
    print(r["episode_index"], r["robot"], r["action_id"], lo, hi, r["instruction"])
```

- `index` 是整轮帧号。`episode_index` 是指令编号。`frame_index` 和 `timestamp` 每条指令从 0 起，以 30 Hz 排列。每帧有 81 维 `observation.state`、`robot_id`（202 或 203）和 `action_id`。后者是动作块编号，数据集没有可直接作为策略监督目标的连续控制向量。
- `meta/action_chunks.parquet` 每块一行。`[dataset_from_index, dataset_to_index)` 是整轮区间，`[episode_from_frame, episode_to_frame)` 是本指令内区间，右端均不包含。块长随执行变化，不能按固定秒数切分。
- 对照并行过程时使用动作起止时间 `start_wall_time`、`end_wall_time` 和帧的 `wall_time`。后者按块起点及帧率计算，跨机器人可能回退，精度取决于两机时钟。需要传感器原始时间戳时读取第 4 节的五路 JSON。合并视频按动作片段拼接，未录制的间隙没有补帧。
- 若长时间停在 `publishing`，保存会话 ID 和状态并联系管理员核查回流。切勿重新执行动作来重试上传。

### 如何判断回流完成

| 检查项 | 可以确认的范围 |
| --- | --- |
| stream.end | pending=[] 表示本次轨迹流无待收块。uploads 给出各节点当时的上传状态。此时 s3_path 已知，文件可能仍在上传。 |
| recording.finished | 每个预期动作块都应有成功事件。检查 data.status=succeeded 和 data.dataset_uri。任务终态可能早于上传，稍后重新查询 events。 |
| manifest_uri | 指向本次 session 目录中的 meta/info.json。具备存储读取权限时，核对 datasets 与各块的 dataset_uri。数据可能位于同级前缀，请按清单读取。 |

### 兼容旧版 · 将多次独立调用汇总成一份本地索引

```
# 将示例 ID 替换为本轮每次请求的 run_id，按实际数量增减
python g2.py index wlr_EXAMPLE1 wlr_EXAMPLE2 --wait 180 > workflow-index.json
```

脚本每 3 秒查询一次，输出 JSON 数组。每项含 run_id、status、s3_path、manifest_uri、datasets 和 upload_reports_complete。退出码 2 表示仍有上报未齐，1 表示查询或校验出错。

> `index` 只为旧请求在本地汇总已有上报，不能将历史 run 补入新会话。R6 和 R7 均可按第 2.4 节查询。R6 只保留整轮索引，R7 新会话额外提供整轮数据集。

模型服务的 API Key 不保证具备 S3 读取权限。如需下载，请向管理员申请对应前缀的只读访问。不要把 API Key 当作对象存储密钥。

![系统时序](02-sequence.svg)

## 10　异常处理、取消与幂等

> Execution error. Do not send any further commands. 收到此消息、发现异常运动或失去可靠反馈时，停止提交新指令。现场有危险时立即使用现场急停，通知值守人员。禁止靠重试、复位或换一个 Key 绕过故障锁。

若运动控制反馈非零故障码或出现碰撞预警，即使上层返回成功也应停止后续提交，按现场规程处置并保留原始反馈。

### 遇到问题时先定位原任务

| 现象 | 下一步 |
| --- | --- |
| 401 或 403 | 检查凭据、WetLab 权限和任务归属。不要转发凭据。 |
| 404 | 核对基地址、模型、工作流名称及 run_id，确认有访问权限。 |
| 409 | 核对前置步骤、同一步重复提交、机器人占用、故障保护、失败会话和幂等键冲突。服务不会自动排队。 |
| 422 或参数错误 | 检查指令、机器、编号组合和多余字段。先重新预览。 |
| 连接中断、超时或 5xx | 执行结果未知。凭 run_id 查询状态和回放，不要假定动作未执行。没有 run_id 时，保留原请求和幂等键，联系管理员核查。 |
| failed 或取消 | 停止本轮后续步骤。记录 diagnostic 和 requires_reconciliation 等可用字段。现场检查、管理员核销故障后再规划。 |
| 缺数据或上传失败 | 保存响应，回放核对缺失块。将 run_id、block、时间和脱敏日志发给管理员。不要为了补数据重做真机动作。 |

### 避免重复执行

模型、动作和工作流的创建接口都支持 `Idempotency-Key` 请求头。使用 1–128 个字母、数字或 `_ . : -`，建议每个新操作生成一个 UUID 并在发出前保存。

如果确需重试同一操作，须先核查原任务及现场，沿用原凭据、同一路径、同一正文和原键。命中时复用原 run，模型入口从头返回事件，其他创建入口返回任务快照。相同键配不同请求可能返回 409。此机制不覆盖信号和取消。

### 需要请求取消时

```
curl -sS -X POST -H "$AUTH" "$R/cancel?reason=operator_request"
```

取消针对调度，已下发的动作可能继续执行。核对机器人实际状态、运行记录和终态后才能决定下一步。退出时清理本机凭据，妥善保管 records 中的位姿数据。
