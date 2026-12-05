# PuppyPi Agent Runtime — 自主漫游行为优化开发 Plan

**项目：** PuppyPi Intelligent Companion Agent（豆豆）  
**文档类型：** 架构分析 + 分阶段实施计划  
**仓库范围：**
- 框架主改：`/home/atom/workdir/agent/runtime`
- 插件/Prompt/Client：`/home/atom/workdir/agent/ppi`
**约束：** 渐进式重构；复用现有 VLM/LLM/ROS Client；本阶段文档确认后再改代码。  
**分析基准日期：** 2026-03-05

---

## 目录

1. [当前系统实际架构](#1-当前系统实际架构)
2. [现有代码与目标架构差距](#2-现有代码与目标架构差距)
3. [目标架构与模块职责](#3-目标架构与模块职责)
4. [核心接口与数据结构](#4-核心接口与数据结构)
5. [调度与异步执行机制](#5-调度与异步执行机制)
6. [分阶段实施计划](#6-分阶段实施计划)
7. [文件级修改清单](#7-文件级修改清单)
8. [测试计划](#8-测试计划)
9. [风险清单与降级方案](#9-风险清单与降级方案)
10. [验收标准映射](#10-验收标准映射)

---

## 1. 当前系统实际架构

### 1.1 仓库分工（基于真实代码）

| 仓库 | 角色 | 关键路径 |
|------|------|----------|
| `agent/ppi` | 领域插件 | `src/agents/ppi_agent/`、`src/agents/sim_agent/` |
| `agent/runtime` | 生命循环框架 | `src/loop.py`、`executor.py`、`context.py`、`service.py` |

`ppi_agent` **没有**自己的 while 主循环；通过 `runtime_plugin.build_agent_spec()` 注册到 runtime 的 `AgentSpec`，由 `ThinkLoop` 驱动。

本仓库**没有**内嵌 PuppyPi 原生 Python SDK。真机控制走：

- ROS1 + rosbridge `ws://{ip}:9090`
- `puppy_control/runActionGroup`（动作组）
- `puppy_control/velocity`（速度脉冲）
- 相机：`web_video_server` HTTP snapshot（默认 2Hz）

### 1.2 当前架构图

```mermaid
flowchart TB
  subgraph ppi_hw [PuppyPi]
    Cam[usb_cam]
    PC[puppy_control]
  end

  subgraph spark [DGX_Spark]
    subgraph runtime_repo [agent/runtime]
      Inbox[MessageInbox]
      Loop[ThinkLoop_0.2Hz]
      Ctx[RuntimeContext]
      Exec[ActionExecutor]
      Debug[DebugHub]
    end
    subgraph plugin [ppi_agent]
      VLM[OpenAICompatVLM]
      Fuse[fuse_prompt]
      LLM[OpenAICompatLLM]
      Parse[parse_actions]
      Client[RosbridgeClient]
    end
  end

  Cam -->|HTTP_snapshot_2Hz| Client
  Client --> Inbox
  Inbox --> Loop
  Loop --> VLM
  VLM --> Fuse
  Fuse --> LLM
  LLM --> Parse
  Parse -->|replace_3to5_actions| Exec
  Exec --> Client
  Client -->|rosbridge_9090| PC
  Ctx --> Fuse
  Exec -->|record_sent| Ctx
  Loop --> Debug
```

### 1.3 端到端数据流（现状）

```text
[usb_cam]
    │ HTTP snapshot @ image_poll_hz
    ▼
RosbridgeClient.subscribe_message("image")
    ▼
MessageInbox（只保留最新帧）
    ▼
ThinkLoop._one_round @ think_hz=0.2
    │
    ├─► VLM.describe(env_template.md) → Scene JSON 文本
    ├─► fuse_prompt(identity + env + history + whitelist)
    ├─► LLM.complete → {reason, actions[3..5]}
    ├─► parse_actions 白名单校验
    └─► ActionExecutor.replace(valid)
              │ 串行
              ▼
        client.run_action
              ├─ action_group → runActionGroup(.d6ac)
              └─ velocity → Stand+Trot 一次，发速 → sleep(cost) → 零速
                    │
                    └─ record_sent → 下一轮 {{history}}
```

### 1.4 关键实现事实

| 能力 | 现状 | 关键文件 |
|------|------|----------|
| 主循环 | 每轮图→VLM→fuse→LLM→parse→replace | `runtime/src/loop.py` |
| 动作执行 | 串行队列；`replace` 清 pending，**不打断**正在跑的动作 | `runtime/src/executor.py` |
| LLM 输出 | 强制 3～5 个底层 `function` | `ppi_agent/prompts/action_prompt.md` |
| 运动 | velocity 开环：发速→sleep→停 | `ppi_agent/src/client.py` `_run_velocity` |
| 转向 | `angle_deg` 按 `cost×(angle/90)` 开环标定，无闭环 | 同上 |
| IMU / 里程计 | **无** | — |
| 距离控制 | **无** `distance_m`，仅 `cost_time_sec` | `proxy/proxy.json` |
| 安全 / 脱困 | **无** | — |
| 行为状态机 | **无** | — |
| 任务生命周期 | **无**；每轮可覆盖未执行动作 | — |
| 记忆 | 已发送动作 `deque(maxlen=20)` | `runtime/src/context.py` |
| 社交动作门控 | **无**；18 项白名单全部对 LLM 开放 | `proxy/proxy.json` |
| Debug | DebugHub + RuntimeService 面板 | `runtime/src/debug.py` |

### 1.5 动作白名单现状（ppi_agent）

**基础运动（velocity）：** `forward` / `back` / `turn_left` / `turn_right`（支持 `angle_deg`）

**社交 / 姿态（action_group）：** `stand` / `sit` / `nod` / `wave` / `shake_hands` / `shake_hand` / `bow` / `lie_down`

**表演（action_group）：** `boxing` / `push_up` / `moonwalk` / `temp` / `kick_ball_left` / `kick_ball_right`

### 1.6 与早期设计文档的偏差

[`docs/design.md`](design.md) 规划的 `protocol/`、`LifeLoop`、`ppi_node/`、WebSocket 帧协议 **尚未落地**。  
当前可用路径是：**AgentSpec 插件 + ThinkLoop + rosbridge Client**。本 Plan 在此路径上演进，不推倒重来。

---

## 2. 现有代码与目标架构差距

| 目标模块 | 状态 | 可直接复用 | 需改造 | 需新增 | SDK 限制 |
|---------|------|------------|--------|--------|----------|
| Perception | 部分 | VLM client、`env_template`、Inbox | Scene 加 `free_space`；多帧差分 | `EnvironmentAnalyzer` | 无深度；距离不可信 |
| WorldState | 缺失 | `RuntimeContext` 可扩展 | 统一状态读写 | `world_state.py` | — |
| BehaviorManager | 缺失 | — | — | 六态行为机 | — |
| TaskManager | 缺失 | — | Think 门控接入 | 任务生命周期 | — |
| LLMPlanner | 部分 | fuse、LLM、identity | 输出 `LLMDecision`；废除 min=3 | `parse_decision` | — |
| MotionController | 缺失 | velocity / action_group | Client 可取消、短脉冲循环 | `motion_controller.py` | 无里程计/连续速度 API |
| SafetyController | 缺失 | — | — | 障碍/卡住/脱困 | 无 IMU |
| ActionExecutor | 已有 | 串行队列、replace | cancel / emergency_stop / 结果回写 | — | 动作组 wait 难中断 |
| Memory | 部分 | history deque | 结果字段、TTL | 方向/失败记忆 | — |

### SDK 硬限制与降级（必须遵守）

| 能力 | SDK 现实 | 降级方案 |
|------|----------|----------|
| 连续运动 | 仅有界速度脉冲 | MotionController 循环短脉冲直至目标或中断 |
| 距离反馈 | 无 | `distance_m → duration` 标定；`actual_distance_m=null` |
| 转角闭环 | 无 IMU | 开环 `angle_deg`；可选视觉粗确认 |
| 卡住检测 | 无里程计 | 运动中多帧差分 + 指令超时；不足则 `UNKNOWN` |
| 紧急停止 | 无专用 API | 立即零速度 + 清队列 + `stand` |
| 动作组中断 | `wait=True` 服务调用 | 优先中断 velocity；动作组尽量短、记录不可中断窗口 |

---

## 3. 目标架构与模块职责

### 3.1 目标架构图

```mermaid
flowchart TB
  subgraph perception [Perception]
    CamMgr[Camera_Inbox]
    VLMClient[VLM_Client]
    EnvAnalyser[EnvironmentAnalyzer]
  end

  subgraph world [WorldState]
    RobotSt[RobotState]
    EnvSt[EnvironmentState]
    SpatialMem[SpatialMemory]
    ActHist[ActionHistory]
  end

  subgraph behavior [Behavior_and_Task]
    BM[BehaviorManager]
    TM[TaskManager]
    Planner[LLMPlanner]
  end

  subgraph control [Motion_and_Safety]
    MC[MotionController]
    SC[SafetyController]
    AE[ActionExecutor]
  end

  CamMgr --> VLMClient --> EnvAnalyser --> EnvSt
  EnvSt --> world
  BM --> TM
  Planner -->|LLMDecision| BM
  TM -->|MotionCommand| MC
  SC -->|interrupt| MC
  SC -->|RECOVERY| BM
  MC --> AE
  AE -->|RosbridgeClient| Robot[PuppyPi]
  MC -->|MotionResult| world
  SC --> world
  TM --> world
```

### 3.2 模块职责

#### Perception

- 输入：最新 JPEG、可选连续帧、当前 RobotState
- 调用既有 VLM；`EnvironmentAnalyzer` 解析/校验结构化环境
- 输出 `EnvironmentState`（含 `free_space`、`hazards`、`confidence`）
- **禁止**把 VLM 猜测距离当作安全真值；未知标 `unknown` / `null`

#### WorldState

- 统一维护：行为、运动、任务、环境、障碍、可通行方向、历史结果、已访问/失败方向
- 所有模块读写同一数据结构，避免矛盾副本

#### BehaviorManager

| 状态 | 含义 | 优先级要点 |
|------|------|------------|
| RECOVERY | 自主脱困 | 最高，不可被普通 LLM 探索覆盖 |
| FOLLOW | 跟随主人 | 高于 EXPLORE |
| INTERACT | 社交互动 | 需明确事件触发 |
| EXPLORE | 自主探索 | 默认漫游 |
| OBSERVE | 观察环境 | 规划前/异常后 |
| IDLE | 等待休息 | 允许无动作 |

#### TaskManager

- 创建 / 启动 / 暂停 / 恢复 / 取消 / 完成 / 超时 / 失败
- **同一时刻一个主动运动任务**
- 新任务不能无条件覆盖；危险/脱困可中断
- `needs_replan()` 门控 LLM

#### LLMPlanner

- 输入：EnvironmentState + WorldState + 当前任务 + 近期事件 + identity
- 输出：**一个**高层 `LLMDecision`（非 3～5 底层动作）
- 不负责逐步 forward、实时避障、紧急停止、脱困

#### MotionController

```python
move_distance(distance_m, speed=None) -> MotionResult
rotate_angle(angle_deg, speed=None) -> MotionResult
stop() -> MotionResult
cancel_motion() -> None
get_motion_state() -> MotionStatus
```

底层用短 velocity 脉冲循环逼近目标；可被 Safety 中断。

#### SafetyController

- 障碍通行性（front/left/right，基于 VLM `free_space` + 置信度）
- 卡住检测（帧差分 + 超时，非单帧）
- 紧急停止、方向选择、脱困策略（限次数、记失败方向）

#### ActionExecutor

- 复用现有串行泵；增加 `cancel` / `emergency_stop`
- 记录开始/结束时间与成功失败
- 底层白名单保留；运动类经 MotionController，社交/表演经门控

#### Memory（轻量）

- 近期事件、动作结果、访问方向、失败方向、障碍摘要
- TTL + maxlen；内存或本地 JSON；不引入向量库/RAG

### 3.3 动作三类管理

| 类别 | 动作 | 调用方 | 规则 |
|------|------|--------|------|
| A 基础运动 | stand, forward, back, turn_left, turn_right | MotionController | 漫游默认通道 |
| B 社交 | nod, wave, shake_hands, shake_hand, bow, sit | BehaviorManager 事件 | 冷却 + 防重复 |
| C 表演 | boxing, push_up, moonwalk, lie_down, temp, kick_* | 明确主人指令/场景 | 漫游禁止 |

IDLE 时禁止随机 B/C；允许不产生动作。

---

## 4. 核心接口与数据结构

### 4.1 枚举

```python
Behavior = Literal["FOLLOW", "EXPLORE", "OBSERVE", "INTERACT", "IDLE", "RECOVERY"]
TaskStatus = Literal[
    "PENDING", "RUNNING", "PAUSED", "COMPLETED", "CANCELLED", "FAILED", "TIMEOUT"
]
MotionStatus = Literal["IDLE", "MOVING", "ROTATING", "STOPPING", "ERROR"]
SpaceStatus = Literal["clear", "blocked", "narrow", "unknown"]
Priority = Literal["low", "normal", "high", "critical"]
```

时间字段统一使用 `time.time()`（epoch 秒，float）。

### 4.2 EnvironmentState

```python
@dataclass
class EnvironmentState:
    summary: str
    terrain: str                          # indoor_flat|cluttered|narrow|outdoor|unknown
    objects: list[dict]                   # name, direction, distance_m=None, confidence
    free_space: dict[str, SpaceStatus]    # front/left/right/rear
    affordances: list[str]
    hazards: list[str]
    confidence: float
    source: str                           # "vlm" | "heuristic" | "merged"
    stamp: float
```

VLM 输出示例目标：

```json
{
  "summary": "室内客厅，机器人位于家具附近",
  "terrain": "indoor_flat",
  "objects": [
    {"name": "cabinet", "direction": "front_right", "distance_m": null, "confidence": 0.92}
  ],
  "free_space": {
    "front": "unknown",
    "left": "blocked",
    "right": "clear",
    "rear": "unknown"
  },
  "affordances": ["observe", "explore"],
  "hazards": [],
  "confidence": 0.85
}
```

### 4.3 RobotState / WorldState

```python
@dataclass
class RobotState:
    motion_status: MotionStatus
    pose_hint: str | None          # UNKNOWN 除非有真实反馈
    last_action: str | None
    connected: bool
    stamp: float

@dataclass
class SpatialMemory:
    visited_directions: list[str]
    failed_directions: list[dict]  # {direction, reason, stamp}
    last_successful_direction: str | None
    known_obstacles: list[dict]
    maxlen: int = 32
    ttl_sec: float = 300.0

@dataclass
class WorldState:
    current_behavior: Behavior
    current_task_id: str | None
    robot: RobotState
    environment: EnvironmentState | None
    spatial: SpatialMemory
    recent_events: list[dict]      # maxlen + TTL
    recent_actions: list[dict]     # 含 result，非仅 sent
    safety_level: str              # ok|caution|blocked|recovering
    updated_at: float
```

### 4.4 Task / Motion / Safety / Decision

```python
@dataclass
class Task:
    task_id: str
    behavior: Behavior
    intent: str
    target: dict | None            # {direction, distance_m, angle_deg?}
    status: TaskStatus
    priority: Priority
    reason: str | None
    created_at: float
    started_at: float | None
    deadline: float | None
    result: dict | None

@dataclass
class MotionCommand:
    command_id: str
    kind: str                      # move_distance|rotate_angle|stop|stand
    distance_m: float | None
    angle_deg: float | None
    speed: float | None
    timeout_sec: float
    cancellable: bool = True

@dataclass
class MotionResult:
    command_id: str
    status: str                    # SUCCESS|FAILED|CANCELLED|TIMEOUT|INTERRUPTED
    actual_distance_m: float | None   # 无传感器时必须 null
    actual_angle_deg: float | None    # 无传感器时必须 null
    duration_sec: float
    error: str | None

@dataclass
class SafetyEvent:
    event_id: str
    kind: str                      # obstacle|stuck|emergency_stop|recovery_step
    detail: dict
    stamp: float

@dataclass
class RecoveryResult:
    success: bool
    steps: list[str]
    chosen_direction: str | None
    attempts: int
    reason: str

@dataclass
class LLMDecision:
    behavior: Behavior
    intent: str
    target: dict | None
    interaction: str | None        # 社交动作名或 null；表演需额外场景校验
    priority: Priority
    reason: str
```

LLM 合法输出示例：

```json
{
  "behavior": "EXPLORE",
  "intent": "move_to_open_space",
  "target": {"direction": "right", "distance_m": 0.8},
  "interaction": null,
  "priority": "normal",
  "reason": "右侧空间较为开阔，适合继续探索"
}
```

IDLE：

```json
{
  "behavior": "IDLE",
  "intent": "observe",
  "target": null,
  "interaction": null,
  "priority": "low",
  "reason": "当前环境稳定，没有需要主动移动的目标"
}
```

### 4.5 数据更新方式

| 数据 | 写入方 | 频率 |
|------|--------|------|
| EnvironmentState | Perception | 感知周期（建议 0.5Hz VLM；帧差分更高） |
| RobotState.motion_* | MotionController / ActionExecutor | 动作边界 |
| Task.* | TaskManager | 状态迁移时 |
| SpatialMemory | TaskManager / SafetyController | 任务结束 / 脱困 |
| recent_actions | ActionExecutor | 动作结束（含 result） |
| safety_level | SafetyController | 安全循环 |
| current_behavior | BehaviorManager | 切换时 |

---

## 5. 调度与异步执行机制

### 5.1 任务调度图

```mermaid
sequenceDiagram
  participant Cam as CameraInbox
  participant Perc as Perception
  participant WS as WorldState
  participant Safe as SafetyController
  participant Think as ThinkGated
  participant BM as BehaviorManager
  participant TM as TaskManager
  participant MC as MotionController
  participant AE as ActionExecutor

  loop image_poll
    Cam->>WS: latest_frame
  end

  loop safety_hz 2to5
    Safe->>WS: read env + frames
    Safe->>MC: cancel_motion if hazard/stuck
    Safe->>BM: enter RECOVERY if needed
  end

  loop perceive_hz
    Perc->>WS: update EnvironmentState
  end

  loop think_hz gated
    Think->>TM: needs_replan?
    alt yes
      Think->>BM: LLMDecision
      BM->>TM: create/replace_task if allowed
      TM->>MC: MotionCommand
      MC->>AE: pulsed velocity / groups
      AE->>WS: MotionResult
      TM->>WS: task COMPLETED/FAILED
    else no
      Think->>Think: skip LLM
    end
  end
```

### 5.2 确定方案要点

1. **Safety 独立 asyncio 任务**（约 2～5Hz）：可读帧差分与 WorldState；可 `cancel_motion`；优先级最高。
2. **Motion 独占锁**：全局仅一个运动命令；新命令必须先 stop/cancel 或排队策略显式定义（默认拒绝并发）。
3. **Think 门控**：仅 `TaskManager.needs_replan()` 为真时调用 LLM。为真条件：
   - 无 RUNNING 任务
   - 任务 COMPLETED / FAILED / TIMEOUT / CANCELLED
   - 重要交互事件
   - 脱困结束请求重规划
   - 当前路径被 Safety 判定不安全且任务已中断
4. **VLM 与 LLM 解耦**：感知可在任务执行中更新 WorldState；**不得**因此无条件改目标。
5. **运动中可停**：velocity 脉冲之间检查 cancel 标志；正在 `sleep` 的脉冲用可中断 sleep。
6. **异常**：API 超时 / 断连 → 安全停止 → 记日志 → 不瞎动；恢复后从 OBSERVE/IDLE 再规划。
7. **退出**：Runtime stop 时 `emergency_stop` + `stand` + 关闭订阅。
8. **演进方式**：在现有 ThinkLoop + Executor 上扩展为 `AgentRuntime` 多协程，**不为 asyncio 而重写全项目**。

### 5.3 漫游主逻辑

```text
启动 → OBSERVE
  → 有主人？ FOLLOW/INTERACT : EXPLORE
  → 选可通行且未失败方向 → 创建 Task
  → MotionController 连续执行
  → 正常完成 / Safety→RECOVERY
  → 更新 SpatialMemory
  → 再 OBSERVE → EXPLORE 或 IDLE
```

目标选择优先级：安全未探索 > 相对开阔 > 非失败方向 > 少转向。

### 5.4 脱困流程（确定性，不靠 LLM）

```text
疑似卡住 → stop → 再观察
  → 安全后退短距 → 选可通行方向 → rotate
  → 再观察 → 恢复探索或报告失败
限制：脱困次数上限；记失败方向；未知空间不盲退；多次失败 → 取消任务 → 请求 LLM
```

---

## 6. 分阶段实施计划

落地策略：**以 `agent/runtime` 扩展框架为主，`ppi_agent`/`sim_agent` 改 Prompt、解析与 Client 适配。**

---

### Phase 1 — MotionController 与连续运动

**目标：** LLM 不再逐步 forward；高层距离/角度目标由本地连续执行。

**涉及 / 修改文件：**
- `runtime/src/executor.py` — cancel、结果回写、可中断 wait
- `runtime/src/loop.py` / `__main__.py` / `service.py` — 接线预留
- `ppi/src/agents/ppi_agent/src/client.py` — `stop_velocity`、可取消 sleep、可选短脉冲 API
- `ppi/src/agents/sim_agent/src/client.py` — 对等 cancel/stop
- `ppi/.../proxy/proxy.json` — 文档化标定参数（可不改动作表结构）

**新增文件：**
- `runtime/src/motion_controller.py`
- `runtime/src/types.py`（MotionCommand / MotionResult 等共享类型）
- `runtime/tests/test_motion_controller.py`
- `runtime/src/configs/motion_calibration.json`（distance→duration、angle 标定）

**核心接口：** 见 §4.4 `MotionCommand` / `MotionResult`；`MotionController.move_distance` / `rotate_angle` / `stop` / `cancel_motion`。

**关键逻辑：**
1. `move_distance(d)` → 按标定拆成 N 次短 `forward`/`back` 脉冲
2. 每脉冲前后检查 cancel / safety interrupt
3. `rotate_angle(θ)` → 复用现有开环 `angle_deg`
4. 无传感器时 `actual_*=null`

**与现有关系：** ActionExecutor 仍是唯一 SDK 调用出口；MotionController 是其上层编排。

**测试用例：**
- mock client：请求 0.8m → 多次 forward，总 duration 符合标定
- cancel 中途 → status=CANCELLED，不再发后续脉冲
- sim_agent：连续前进视觉上不「一步一停等 LLM」

**验收：** 测试场景 1（连续前进）、场景 2（非固定角度，至少支持任意 `angle_deg`）。

**风险 / 降级：** 开环距离误差大 → 缩短单次目标（0.4～1.0m）+ 保守标定；先只保证连续与可取消。

---

### Phase 2 — SafetyController 与自主脱困

**目标：** 独立安全层；障碍/卡住可中断运动并脱困。

**新增文件：**
- `runtime/src/safety_controller.py`
- `runtime/src/vision_motion.py`（帧差分 / 简易位移启发）
- `runtime/tests/test_safety_controller.py`

**修改文件：**
- `runtime/src/motion_controller.py` — 注册 interrupt 回调
- `runtime/src/service.py` / `__main__.py` — 启动 safety task
- `ppi_agent` client — 确保零速发布可靠

**核心接口：**
- `evaluate(world) -> list[SafetyEvent]`
- `request_emergency_stop()`
- `run_recovery(world) -> RecoveryResult`

**关键逻辑：** 见 §5.4；卡住需「运动中 + 多帧低变化 + 超时」联合，禁止单帧误判。

**测试：** 模拟 front=blocked；模拟卡住；脱困次数上限；不可盲退。

**验收：** 场景 3（墙角脱困）、4（家具避障）、7（运动中断）。

**风险 / 降级：** VLM 延迟 → Safety 用最近 free_space + 帧差分；置信度低时只减速/停止，不激进转向。

---

### Phase 3 — BehaviorManager 与 TaskManager

**目标：** 行为状态机 + 任务生命周期；Think 门控。

**新增文件：**
- `runtime/src/behavior_manager.py`
- `runtime/src/task_manager.py`
- `runtime/tests/test_task_manager.py`
- `runtime/tests/test_behavior_manager.py`

**修改文件：**
- `runtime/src/loop.py` → 演进为门控 Think（可改名 `agent_runtime.py` 或保留 ThinkLoop 并扩展）
- `runtime/src/context.py` — 与 WorldState 对齐或委托
- `runtime/src/registry.py` — AgentSpec 扩展 `parse_decision`（过渡期双轨）

**关键逻辑：**
- 一主动运动任务；RECOVERY 优先
- `needs_replan()` 门控
- 社交/表演仅 INTERACT + 事件

**验收：** 任务不被每轮 LLM 打断；RECOVERY 不被探索覆盖；IDLE 可维持。

**风险 / 降级：** Spec 变更兼容 — 旧 `parse_actions` 保留一段时间，feature flag `decision_mode=high_level|legacy`。

---

### Phase 4 — LLM Planner 与 Prompt 重构

**目标：** LLM 只出高层行为目标；禁止随机表演。

**修改文件：**
- `ppi_agent/prompts/action_prompt.md` → 改为 `decision_prompt.md`（或同文件重写）
- `ppi_agent/prompts/identity.md` — 性格保留，去掉「凑动作」暗示
- `ppi_agent/prompts/env_template.md` — 增加 `free_space` / `hazards`
- `ppi_agent/fuse.py` — 注入 WorldState / 当前任务 / 事件
- `ppi_agent/parse_actions.py` → 新增 `parse_decision.py`（可同文件双函数）
- `sim_agent` 对应文件同步
- `runtime` 配置：删除硬性 `min_actions=3`

**核心：** 严格校验 `LLMDecision`；非法不执行；不允许底层 function 列表。

**测试：** 解析合法/非法 JSON；IDLE；interaction 门控；legacy flag。

**验收：** 场景 5（IDLE）、6（互动）；无随机 nod/表演。

**风险 / 降级：** 模型偶发旧格式 → 检测到底层 actions 则拒绝并记错误，不执行。

---

### Phase 5 — WorldState、空间记忆与运行日志

**目标：** 统一状态、方向记忆、可调试日志；轻量 Dashboard 字段。

**新增文件：**
- `runtime/src/world_state.py`
- `runtime/src/memory_store.py`（TTL deque / 可选 JSON 落盘）
- `runtime/src/run_log.py`

**修改文件：**
- `runtime/src/debug.py` / `service.py` — 暴露 behavior/task/motion/safety/vlm/llm
- `runtime/tools/debug/server.py` — 面板字段扩展（不强制新前端）

**日志记录项：** VLM/LLM I/O、行为切换、Task 生命周期、Motion 过程、Safety 事件、API 耗时、异常；`actual_distance_m` 无传感则为 null。

**验收：** 失败方向不立刻重试；终端/Debug 可看到当前任务与安全状态。

---

### Phase 6 — 集成测试与漫游行为优化

**目标：** 八大场景验收；标定调参；文档收尾。

**工作：**
- mock 集成测试 + sim_agent 联调 + 真机（可选）清单
- 调 `motion_calibration.json`、safety 阈值、think 门控
- 更新 `docs/design.md` 交叉引用本 Plan
- 确认双 agent（ppi/sim）行为一致

**验收：** §10 全场景；异常场景 8（超时/断连安全停）。

---

## 7. 文件级修改清单

### 7.1 agent/runtime（新增）

| 文件 | Phase | 说明 |
|------|-------|------|
| `src/types.py` | 1 | 共享枚举与 dataclass |
| `src/motion_controller.py` | 1 | 连续运动编排 |
| `src/configs/motion_calibration.json` | 1 | 开环标定 |
| `src/safety_controller.py` | 2 | 安全与脱困 |
| `src/vision_motion.py` | 2 | 帧差分启发 |
| `src/behavior_manager.py` | 3 | 行为状态机 |
| `src/task_manager.py` | 3 | 任务生命周期 |
| `src/world_state.py` | 5 | 统一世界状态 |
| `src/memory_store.py` | 5 | 轻量记忆 |
| `src/run_log.py` | 5 | 结构化运行日志 |
| `tests/test_motion_controller.py` | 1 | |
| `tests/test_safety_controller.py` | 2 | |
| `tests/test_task_manager.py` | 3 | |
| `tests/test_behavior_manager.py` | 3 | |
| `tests/test_parse_decision.py` | 4 | 若解析放 runtime 测插件回调 |

### 7.2 agent/runtime（修改）

| 文件 | Phase | 说明 |
|------|-------|------|
| `src/executor.py` | 1–2 | cancel、emergency_stop、结果 |
| `src/loop.py` | 3–4 | 门控 Think、决策路径 |
| `src/context.py` | 3–5 | 与 WorldState 协同 |
| `src/registry.py` | 3–4 | AgentSpec 扩展 |
| `src/__main__.py` | 1–5 | 装配新模块 |
| `src/service.py` | 1–5 | RuntimeService 装配 |
| `src/debug.py` | 5 | 状态面板 |
| `src/configs/runtime.json` | 4 | 去掉强制 min_actions；加开关 |

### 7.3 agent/ppi（修改）

| 文件 | Phase | 说明 |
|------|-------|------|
| `src/agents/ppi_agent/src/client.py` | 1–2 | stop/cancel、可中断 velocity |
| `src/agents/sim_agent/src/client.py` | 1–2 | 对等 |
| `src/agents/ppi_agent/prompts/*` | 4 | decision + env + identity |
| `src/agents/sim_agent/prompts/*` | 4 | 同步 |
| `src/agents/ppi_agent/fuse.py` | 4–5 | WorldState 上下文 |
| `src/agents/sim_agent/fuse.py` | 4–5 | 同步 |
| `src/agents/ppi_agent/parse_actions.py` | 4 | `parse_decision` |
| `src/agents/sim_agent/parse_actions.py` | 4 | 同步 |
| `src/agents/*/runtime_plugin.py` | 4 | 注册新回调 |
| `src/agents/*/tests/*` | 4 | 决策解析单测 |
| `docs/PUPPYPI_AGENT_RUNTIME_PLAN.md` | 文档 | 本文件 |
| `docs/design.md` | 6 | 增加指向本 Plan 的说明（可选） |

### 7.4 明确不改 / 暂不引入

- 不训练新模型、不引入 VLA/SLAM/向量库
- 不更换 DGX Spark、不改机器人侧 ROS 包（除非后续单独 bringup）
- 不删除现有 action_group 能力
- 不为 asyncio 整体重写 Console/Sim 前端

---

## 8. 测试计划

### 8.1 单元 / 组件

| 模块 | 用例要点 |
|------|----------|
| MotionController | 脉冲拆分、cancel、超时、互斥 |
| ActionExecutor | emergency_stop、结果回写 |
| SafetyController | 障碍中断、卡住联合条件、脱困上限 |
| TaskManager | 生命周期、needs_replan、拒绝非法覆盖 |
| BehaviorManager | RECOVERY 优先、IDLE 无动作 |
| parse_decision | 合法/非法/旧格式拒绝 |
| SpatialMemory | TTL、失败方向 |

### 8.2 场景验收（对应需求 §12）

| 场景 | 预期要点 | Phase |
|------|----------|-------|
| 1 连续前进 | 不逐步等 LLM；无 stand/nod 填充 | 1+4 |
| 2 非固定角度 | `angle_deg` 任意；不左右横跳 | 1 |
| 3 墙角脱困 | 停→退→转→重选；不重复无效前进 | 2 |
| 4 家具边缘 | 障碍可中断；不因 LLM 延迟继续撞 | 2 |
| 5 空闲 | IDLE；无随机社交/表演 | 3+4 |
| 6 主人互动 | 事件触发一次社交 + 冷却 | 3+4 |
| 7 运动中断 | Safety 中断；任务状态明确；无双运动 | 2+3 |
| 8 模型/网络异常 | 安全停、记日志、恢复策略 | 2+5 |

### 8.3 联调顺序

1. `client_mode=mock` + mock VLM/LLM  
2. `sim_agent`  
3. `ppi_agent` + ros（真机，保守距离）

---

## 9. 风险清单与降级方案

| ID | 风险 | 影响 | 降级 / 缓解 |
|----|------|------|-------------|
| R1 | 无 IMU/里程计 | 距离/转角不精确 | 开环标定；`actual_*=null`；短目标 |
| R2 | VLM 延迟与误检 | 晚停或误停 | Safety 用帧差分；低置信只停不转 |
| R3 | 动作组 `wait` 难中断 | 脱困延迟 | 运动主路径用 velocity；动作组短 |
| R4 | LLM 仍输出旧 actions | 行为回退 | 严格拒绝；feature flag |
| R5 | 双 agent 代码重复 | 漂移 | Phase 4+ 同步改；中期抽共享包 |
| R6 | ThinkLoop 大改回归 | 现有 demo 挂 | `decision_mode=legacy` 过渡 |
| R7 | 帧差分光变误触发卡住 | 乱脱困 | 多条件 + 冷却 + UNKNOWN |
| R8 | 标定与地面差异 | 走过/走不够 | 可配置 calibration；真机微调 |
| R9 | rosbridge 断连 | 失控感 | 心跳/health；断连即停 |
| R10 | 过度工程 | 交付慢 | 严格按 Phase；不上 SLAM/RAG |

---

## 10. 验收标准映射

行为表现优先，不以模块数量验收。

| 需求验收项 | 依赖 Phase | 完成定义 |
|------------|------------|----------|
| 连续移动任务 | 1, 3, 4 | 单 Task 内本地脉冲循环完成距离目标 |
| 目标角度转向 | 1 | `rotate_angle` + 开环 angle_deg |
| 环境反馈闭环 | 2, 5 | WorldState.free_space 驱动 Safety |
| 自主脱困 | 2 | 确定性 Recovery，不经 LLM |
| 无随机表演 | 3, 4 | 动作分类 + 门控 + IDLE |
| 任务连续性 | 3 | needs_replan 门控 |
| 可调试 | 5 | run_log + DebugHub 字段 |
| 异常安全 | 2, 5 | 超时/断连 → emergency_stop |

---

## 附录 A — 当前 vs 目标决策路径

```text
现状:
  VLM 文本 + history + 全白名单
       → LLM → 3..5 底层动作 → replace 队列

目标:
  VLM 结构化 EnvironmentState + WorldState + Task
       → LLM → 单个 LLMDecision
       → BehaviorManager → TaskManager
       → MotionController ↔ SafetyController
       → ActionExecutor → ROS
```

## 附录 B — AgentSpec 演进（确定方向）

过渡期：

```python
@dataclass
class AgentSpec:
    # ... 现有字段保留 ...
    parse_actions: ParseActionsFn          # legacy
    parse_decision: ParseDecisionFn | None # new
    decision_prompt_fuse: FusePromptFn | None
```

稳定后 Think 只走 `parse_decision`；legacy 由配置关闭。

## 附录 C — 开环标定初始建议

写入 `motion_calibration.json`（真机再测）：

```json
{
  "forward_speed_x": 5.0,
  "meters_per_sec_estimate": 0.12,
  "pulse_duration_sec": 0.6,
  "turn_left_cost_sec_per_90deg": 4.5,
  "turn_right_cost_sec_per_90deg": 4.5,
  "max_explore_distance_m": 1.0,
  "stuck_frame_diff_threshold": 0.02,
  "stuck_timeout_sec": 3.0,
  "max_recovery_attempts": 3
}
```

数值仅为起点；`meters_per_sec_estimate` 必须实机标定，文档中明确为估计值。

---

## 附录 D — 实施顺序一览

```text
Phase1 MotionController ──► Phase2 Safety/Recovery
         │                         │
         └────────► Phase3 Behavior+Task ◄─┘
                         │
                         ▼
                   Phase4 LLM Decision Prompt
                         │
                         ▼
                   Phase5 WorldState + Logs
                         │
                         ▼
                   Phase6 Integration + Tune
```

---

**文档状态：** 已确认。  

**实施进度：**
- Phase 1（MotionController / 连续运动 / cancel / Client 可中断 velocity）：**已完成**
- Phase 2（SafetyController / 帧差分 / 脱困）：**已完成**
- Phase 3（BehaviorManager / TaskManager / Think 门控 AgentLoop）：**已完成**
- Phase 4（LLMDecision Prompt / 解析 / Mock）：**已完成**
- Phase 5（WorldState / RunLogger / Debug status）：**已完成**
- Phase 6（真机联调与标定微调）：待开始
)
