---
title: "控制环"
description: "把远端动作块变成每个控制 tick 一个目标，并读懂控制环的报告。"
---

模型不是每 33 毫秒回答一次“下一步做什么”。它一次给你一小段未来动作，也就是一个**动作块**：`horizon` 行目标，每个控制 tick 一行。控制环接过这段动作，按拍子一行一行送出去；与此同时，下一块正在网络上赶来。

[`Robot.run_episode`](../sdk/robot.md) 和 [`robotctl run`](../sdk/robotctl.md) 已经替你做了这件事。如果你直接调用 [`PolicyClient`](../sdk/policy-client.md)，调度就是你的程序的事。

## 频率

控制环默认跟着模型在握手里声明的 `control_hz` 走。机器人文件里的 `control.control_hz` 可以覆盖它；除非你验证过另一套时序，否则别改。按 30 Hz 训练的模型，每一行就是 33 ms 后的目标。哪怕驱动底下的厂商控制器跑得更快，也不要自己改拍子。

## 一拍里发生什么

每个 tick 都走同一条流水线：

```text
read_state ──▶ workspace check ──▶ request a chunk? ──▶ install arrived chunks
                                     (background)              │
   sleep to the next tick ◀── command ◀── safety filter ◀── pop this tick's row
```

1. **读机器人。** `driver.read_state()` 给你关节位置，也可以带速度、末端位姿和夹爪状态，单位都是 SI。
2. **看工作空间。** 设了 `safety.workspace`，而末端已经在框外，episode 当场结束。
3. **该要下一块了吗？** 队列里的行不多于 `prefetch_threshold`，又没有请求在途，控制环就组装一次观测，交给后台线程发出去。观测里有刚读到的状态、模型要的每路相机最新帧（已经缩放到模型要求的尺寸）、请求的传感器通道，以及指令。这一拍不等回复；只有 episode 的第一块例外。
4. **装进队列。** 回来的动作块先变成绝对 `Command`，用驱动自己的单位和坐标系（适配器把协议里 0 到 1 的夹爪还原成原始量程，把基座坐标系还原成机械臂自己的坐标系），再按 tick 合并进队列。
5. **取走这一拍的行。** 队列交出当前 tick 的目标；没有就空手。
6. **过滤。** [安全过滤器](safety.md)把它压进关节限位、每拍步长和工作空间。
7. **下发。** `slow` 和 `live` 下，过滤后的目标交给 `driver.command()`；`dry_run` 只计数，不下发，但欠载、异常或停止时仍可能调用 `driver.hold()`。
8. **睡到下一拍。** 这一拍的工作超过周期，就记一次迟到 tick，然后立刻开始下一拍。

没有硬件时，先用[本地集成测试](testing.md)的模拟组件。

## 动作块怎么落到 tick 上

动作块的第 `i` 行属于 `obs_tick + i` 这一拍，`obs_tick` 是产生这块的那次观测所在的拍。块在路上走了几拍，开头几行就已经过期。控制环把它们**丢掉**，不会补放：

```text
tick      10   11   12   13   14   15   16   17   18   19
obs        ●  (request sent at tick 10, answer arrives at tick 13)
chunk     r0   r1   r2   r3   r4   r5   r6   r7   r8   r9
executed                 r3   r4   r5   r6   r7   r8   r9
                ╰─ dropped_rows += 3 ─╯
```

重放这些行，机械臂每收到一块就会比自己的计划晚一个往返；丢掉它们，机械臂才停在模型预期的位置。摘要里的 `dropped_rows` 记的就是这些行。延迟变大时它也会变大，这不是故障。

新块只覆盖它在队列里对应上的那些 tick；更早排好的行原样保留，所以换块时不会有断点。

## 预取：别让缓冲见底

当前块快用完时，队列只剩 `prefetch_threshold` 行，控制环就提前要下一块。这些行是一段缓冲，用来盖住请求的往返。经验规则只有一句：

```text
prefetch_threshold / control_hz  >  round-trip time
```

30 Hz 下，默认的 `prefetch_threshold: 10` 是 333 ms。公网往返 400 ms 时，大概要 15 到 20 行。阈值应贴近一块实际能补进来的行数：`horizon` 减去往返占用的 tick。再高只会让控制环在块刚到达时就再要下一块；再低则缓冲不够。

缓冲在下一块到达前见底，这一拍就没有可执行的行。这叫**欠载**：机械臂保持上一个目标。如果 `safety.stale_ms`（默认 300 ms）内还是没有新目标，控制环调用 `driver.hold()`，记一次**保持**，等下一块到达后再从实测状态继续。

### 流水线

`in_flight: 2` 或更大时，控制环可以同时保留多个在途请求，把它们的到达时间错开，让新块的第一行正好接上旧块的最后一行。往返时间比一块还长时，这个设置很有用。它要求客户端能并发处理请求；标准 `/act` 会话一次只应答一个观测，所以控制环在那里把 `in_flight` 钳到 1，并会明确告诉你。

## 接缝

两次观测算出的两块，在交界处不一定接得上。三个设置可以把它抹平：

| 设置 | 作用 |
| --- | --- |
| `blend: linear`, `blend_steps: N` | 新块的前 `N` 行与它们替换掉的旧行混合，权重从旧到新逐渐升起。 |
| `smoothing: 0.5` | 每条命令只从上次目标向新目标挪一部分，相当于每个 tick 做一次指数移动平均。`1.0`（默认）关掉。 |
| `execute_steps: N` | 每块最多用 `N` 行。块越短，计划越新，请求也越多。 |

平滑会让机械臂落后于自己的计划。优先用混合；只有控制器抖得明显时才用平滑。

## episode 怎么结束

| `stopped` | 原因 | 机械臂的动作 |
| --- | --- | --- |
| `null` | 跑满 `max_steps` | 保持上一个目标 |
| `operator` | `robotctl run` 里按 Ctrl+C，或 Python 里触发 `stop` | 保持 |
| `gateway stop: <reason>` | 网关返回 `stop`（控制台或 API 停止） | 保持 |
| `safety: <reason>` | 连续被限制的命令太多，或末端离开工作空间 | 保持 |
| `<Exception>: <message>` | 驱动、相机、传感器或网络出错 | 保持，并抛出错误 |

## 读摘要

`robotctl run` 每个 episode 打一行 JSON；`--output eps.jsonl` 把同样的行追加到文件。`Robot.run_episode` 以 dict 返回同样的键。

先看这三个：

- `underruns` 和 `holds` 大于 0：缓冲不够，调大 `prefetch_threshold`，或者检查网络。
- `late_tick_pct` 偏高：本地这一拍没干完，驱动或相机太慢。
- `safety.clamped` 大于 0：目标被限幅，先查单位、关节符号和夹爪量程，不要调高限值。

完整字段：

| 键 | 含义 | 正常值 |
| --- | --- | --- |
| `ticks` | 已运行的 tick 数 | 未提前停止时为 `max_steps` |
| `commands_sent` | 到达驱动的命令数 | `slow` 和 `live` 下为 `ticks - underruns`；`dry_run` 下为 0 |
| `inferences` | 收到的动作块数 | 约为 `ticks / (horizon - prefetch_threshold)` |
| `late_tick_pct` | 工作时间超出周期的 tick 占比 | 接近 0；偏高说明驱动或相机太慢 |
| `underruns` | 没有可执行行的 tick 数 | 0；否则调大 `prefetch_threshold` |
| `holds` | 没有目标超过 `stale_ms` 后保持机械臂的次数 | 0 |
| `dropped_rows` | 到达时已经过期的动作块行数 | 随延迟增大；这是正常现象 |
| `rtt_p50_ms`, `rtt_p99_ms` | 请求往返时间的中位数和 99 分位数 | 低于 `prefetch_threshold / control_hz` |
| `server_p50_ms` | 在网关和模型中花费的时间 | 取决于模型 |
| `network_p50_ms` | 往返时间减去服务端时间 | 网络所占的部分 |
| `frame_skew_warnings` | 相机帧比状态旧超过 `max_frame_skew_ms` 的观测数 | 0；否则说明相机太慢 |
| `safety.clamped`, `safety.reasons` | 被安全过滤器修改的命令数，以及原因 | 0；见[安全与模式](safety.md) |
| `stopped` | episode 提前结束的原因 | `null` |

## 调优清单

- 出现欠载或保持：调大 `prefetch_threshold`；链路慢时设置 `jpeg_quality: 90`；或者请操作员换成更快的模型配置。
- `network_p50_ms` 偏高：发送 JPEG（`jpeg_quality`），或换用离机器人更近的网关。
- 迟到 tick：`driver.command()` 或 `read_state()` 阻塞太久。把高频插值放进 `command()`，并保证在一个 tick 内返回。
- 动作块之间的接缝不平滑：使用 `blend: linear`，`blend_steps: 3` 到 `5`。
- 安全限制频繁触发：单位、关节符号或夹爪范围有误。修正这些设置，绝不能调高限值来掩盖这些触发。

这些键都放在机器人文件的 `control:` 下；见[机器人文件参考](../sdk/robot-file.md)。
