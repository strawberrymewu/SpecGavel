# SpecGavel：通用开源服务端自主测试框架——开源评估与架构设计

> **设计前提**：面向社区开源、从零构建通用框架 `SpecGavel`；先基于 GitHub 现有开源项目做机制比对与能力边界评估，明确**哪些复用成熟开源轮子、哪些真正需要自研**，并以**“确定性 Harness 底座先行（Layer 1）+ 可插拔多 Agent 自主编排（Layer 2）”**的架构落地，确保“完整预言机锁定 → 门禁准备 → 隔离执行 → 确定性与独立双层裁决 → 双层状态机有界归因 → 修复回归闭环”全链路严谨可靠。

---

## 一、GitHub 现有开源项目调研与评估（机制比对）

围绕“Spec 驱动 + 确定性测试护栏（Harness）+ 多 Agent 自主收敛 + 独立裁判 + 修复回归与证据链”目标，我们对 GitHub 上四类代表性开源项目进行了机制调研与能力边界评估：

### 1.1 开源项目评估矩阵

| 类别 | 代表项目（GitHub 仓库） | 核心能力 | 机制局限（为什么不能直接满足目标） | 复用评估结论 |
|---|---|---|---|---|
| **Spec 契约 Fuzz 类** | **[schemathesis/schemathesis](https://github.com/schemathesis/schemathesis)**<br>**[microsoft/restler-fuzzer](https://github.com/microsoft/restler-fuzzer)**<br>**[WebFuzzing/EvoMaster](https://github.com/WebFuzzing/EvoMaster)** | 基于 OpenAPI / GraphQL / RPC 自动生成海量变异请求，探测服务端 5xx 崩溃、Schema 违规与有状态依赖链 | 1. 只懂接口格式（类型/必填），**不懂自然语言业务规则**（如“满减按比例分摊”、“并发抢券仅 1 次成功”）；<br>2. 无法校验 DB/缓存/异步状态落盘与基准实体变化；<br>3. 无 AI 失败归因、修复回归联动与业务缺陷报告 | **部分复用**：可将 `schemathesis` 作为框架的一个**契约 Fuzz 插件**，专攻接口健壮性与 5xx 兜底，不自写 Fuzzer |
| **声明式 YAML 执行器类** | **[taverntesting/tavern](https://github.com/taverntesting/tavern)**<br>**[ovh/venom](https://github.com/ovh/venom)**<br>**[Orange-OpenSource/hurl](https://github.com/Orange-OpenSource/hurl)** | 用 YAML/纯文本编排多步 HTTP/RPC/DB 断言（`tavern` 基于 `pytest`；`venom` 原生支持 SQL/Redis 断言插件） | 1. 纯静态执行器，**无需求 Spec 解析与双向追踪**；<br>2. 复杂计算/并发不变量写进 YAML 会退化成难维护的脚本 DSL；<br>3. 无 Pre-flight 门禁、无四象限归因、无独立 Verifier | **借鉴/复用底座**：底层执行直接复用 `pytest` + `httpx`；常规断言用声明式契约，复杂/并发校验下沉到只读锁定的纯 Python Oracle 函数 |
| **流量录制回放类** | **[keploy/keploy](https://github.com/keploy/keploy)** | 捕获真实 API 流量及下游 DB/依赖调用，自动生成回归用例与数据 Mock | 1. 强依赖已有线上/测试流量，**无法在需求刚出、尚无流量时做 Spec 驱动设计**；<br>2. 依赖 Mock 会掩盖真实 DB/缓存/下游联动 Bug | **不作为主框架**：仅适合作为补充回归手段，无法替代正向业务与真实状态联动测试 |
| **AI Agent 测试原型类** | **[benoitdurand/testing_agent](https://github.com/benoitdurand/testing_agent)** 及社区 `LLM + OpenAPI -> pytest` 模板 | 用 LLM 读取 OpenAPI/Prompt 生成 `pytest` 代码，失败后将报错喂回 LLM 自动修改脚本重跑（Self-Healing） | **存在致命架构缺陷**：<br>1. **生成者兼任唯一裁判**：LLM 失败后常“放宽断言”或“悄悄篡改输入参数凑通过”，造成假绿；<br>2. **缺少 Test Harness 硬护栏**：无环境健康门禁、无实体级并发隔离、无基线事实快照与脱敏证据包 | **参考反面教训**：验证了单 Agent “生成+自愈”闭环不可靠，必须锁定完整测试向量（前置+输入+预期）并分离执行与裁决 |

### 1.2 调研总结论（Build vs. Reuse 边界）
- **GitHub 上已经很成熟、绝不自己重造的轮子**：
  - 测试运行器与并发调度：`pytest` + `pytest-xdist` + `pytest-asyncio`
  - HTTP 客户端与重试：`httpx` + `tenacity`
  - 契约 Fuzz 探测：`schemathesis`（可选插件）
  - 数据校验与 DB/Redis 连接：`pydantic` v2 + `sqlalchemy` + `redis-py`
- **GitHub 上目前空白、真正需要 `SpecGavel` 构建的核心价值**：
  1. **完整预言机（Complete Oracle）锁定层**：不仅锁预期，更把「前置条件 + 关键输入向量 + 断言 / 纯 Python Oracle 函数」物理锁定（SHA-256），堵住“改断言或改输入凑绿”；
  2. **零 LLM 依赖的确定性 Harness 底座（Layer 1）**：独立可用的 `pytest` 插件，提供 Pre-flight 门禁、主体与业务主键追踪隔离、前置基准实体 + 写后状态快照、全量原始报文捕获与集中式统一脱敏；
  3. **确定性与独立 AI 双层裁判**：零成本的确定性覆盖/状态门禁先行，高风险与语义校验交由上下文隔离的 `IndependentVerifier` 基于完整原始事实裁决；
  4. **双层正交状态机（Run 级 + Case 级）**：单用例 `PRODUCT_BUG` 只停该用例并取证，不阻断其他规则继续暴露缺陷；`DATA_ISSUE` 仅单用例重试；所有模式（含修复回归）强制先过 `PREFLIGHT_CHECK`；
  5. **可审计 Evidence Bundle 与度量体系**：脱敏全量现场、基准与变更 Diff、覆盖率、人工介入率与修复回归闭环状态一体化交付。

---

## 二、SpecGavel 通用开源框架架构设计（双层双核架构）

`SpecGavel` 采用 **“Layer 1 确定性 Harness 底座（零 LLM 可独立运行） + Layer 2 受控 Agent 运行时（Runtime + 轻量 Skill 联邦）”** 双层架构：
- **明确角色边界**：**Agent** 决定下一步做什么 → **Skill** 指导怎么做 → **Tool Gateway** 提供受控确定性能力 → **Harness** 管理状态持久化（`state.json`）、权限策略（`PolicyEngine`）、三层质量门禁（`Hooks`）与证据收口。
- **渐进启用**：团队手写或用外部 AI 工具生成的 `pytest` 用例可直接挂载 Layer 1 获得门禁、防篡改与证据包能力（适合日常 CI 回归）；开启 Layer 2 后即可由受控 Agent 运行时驱动从需求拆解、诊断修复到回归收敛的闭环。

### 2.1 分层架构图

```mermaid
flowchart TB
    subgraph Inputs["标准输入层（开源通用）"]
        I1["需求 Markdown / OpenAPI 3.x"]
        I2["本地 Git Diff / 历史 bug_reports"]
        I3["已锁定的契约与纯函数 Oracle (contracts / oracles)"]
    end

    subgraph Layer2["Layer 2：受控 Agent 运行时与轻量 Skill 联邦（可选插拔）"]
        R1["6-Skill 联邦: 01需求 / 02设计 / 03数据 / 04执行 / 05诊断 / 06回归"]
        R2["RunOrchestrator + StateStore (state.json 断点续跑 & 防空转判据)"]
        R3["ToolGateway + PolicyEngine (分阶段权限矩阵 + 人工审批门)"]
        R4["三层质量门禁 Hooks (输入门禁 / 执行门禁 / Before-Delivery 交付门禁)"]
        R5["IndependentVerifier (上下文隔离语义裁判)"]
    end

    subgraph Layer1["Layer 1：确定性 Harness 核心底座（零 LLM 可独立运行）"]
        H1["Pre-flight Gate (所有模式必经体检 / ENV_BLOCKED)"]
        H2["Complete Oracle Lock (测试向量 + 断言 + 纯函数 Oracle 三哈希锁)"]
        H3["主体/主键隔离 + 基准与写后状态观测 (StateObserver)"]
        H4["httpx Hook 全量原始抓包 + 集中式脱敏 (EvidenceRedactor)"]
        H5["CaseStateMachine (单用例重试/熔断) & Deterministic Audit Gate"]
        H6["Evidence Bundle 打包器与度量器 (evidence)"]
    end

    subgraph OSS_Base["直接复用的开源底座（不重复造轮子）"]
        B1["pytest + pytest-xdist + pytest-asyncio"]
        B2["httpx + tenacity"]
        B3["SQLAlchemy + redis-py / 只读 API 观测"]
        B4["schemathesis (可选: OpenAPI 契约 Fuzz 插件)"]
    end

    I1 --> R1
    I2 --> R2
    R1 <--> R2
    R2 <--> R3
    R2 --> R4
    I3 --> H2
    R3 --> Layer1
    R4 --> H5
    Layer1 --> OSS_Base
    H6 --> R5
    R5 --> R2
    H6 -. "OPEN Bug + Git Diff 回归重入" .-> R2
```

---

## 三、核心模块职责（精简聚焦，只做缺失环节）

### 3.1 `spec_graph/` & `contracts/` + `oracles/`：完整预言机与影响面追踪
- **输入**：本地 Markdown 需求 + OpenAPI 契约 + 历史 `bug_reports/`。
- **核心产物（完整 Oracle 物理分离）**：
  1. `SpecContract`：将每条规则拆为 `condition`、`action`、`constraints`、`acceptance`，绑定全局唯一 `rule_id`。
  2. **完整测试向量契约（`contracts/<suite>.contract.yaml`）**：不仅包含断言，而是成对锁定 **`preconditions`（基准实体条件）+ `inputs`（关键业务输入向量）+ `assertions`（含显式 `targets` 观测表/资源清单）**。胶水脚本不得篡改关键业务输入或预期。
  3. **只读纯函数 Oracle（`oracles/*.py`）**：针对“多商品比例分摊”“并发 10 次抢券仅 1 次成功”等 YAML 难以表达的复杂/并发不变量，采用只读锁定的纯 Python Oracle 函数，输入仅为客观抓包与状态快照，禁止外部副作用。
- **核心机制**：每条契约断言/Oracle 强制绑定 `source_rule_id`；当代码产生 `Git Diff` 或缺陷修复重新提交时，精准圈选受影响规则及未关闭缺陷关联用例。

### 3.2 `harness_guard/`（Layer 1 核心）：独立于 LLM 的安全笼
1. **Mandatory Pre-flight Gate（强制开跑门禁）**：无论是常规执行（`run`）还是修复回归（`regress`），启动业务用例前必先执行连通性与账号探活。任一失败直接退出（Exit Code `2` = `ENV_BLOCKED`）。
2. **Complete Oracle Immutability Lock（全链路防篡改锁）**：运行前、胶水脚本 Patch 审批后、封存证据前，对 `SpecContract`、`contracts/*.contract.yaml`、`oracles/*.py` 三者**各自的文件内容 SHA-256** 进行核验，任何未授权修改直接抛出 `ContractTamperError`。
3. **Subject & Primary-Key Isolation + Baseline Capture（主体/主键隔离与基准事实采集）**：
   - 不依赖外部被测系统存在 `run_id` 数据库字段，而是通过 `SubjectAllocator` 为并发/单用例分配独立主体（`actor_id` / `tenant_id` / 幂等键），并从 HTTP 请求与响应中自动提取业务主键（如 `order_id`、`coupon_id`）传入 `StateObserver` 做**主键级精确查询**，彻底消除并发串扰。
   - 支持声明 `baseline_targets`（如商品原价、活动门槛配置等前置基准实体），连同写操作前后的 `StateDiff` 一起采集，确保独立裁判能自己算清业务账，不再陷入“只见 ID 不见事实”的盲区。
   - 支持异步有界轮询（`eventual_timeout_sec`，复用 `tenacity`）及无直连 DB 权限时的只读 API / 黑盒查询降级。
4. **Raw Capture & Centralized Redaction（全量原始采集与集中脱敏）**：
   - Harness 通过 `httpx` Hook 自动持久化全量 HTTP 请求/响应；
   - **脱敏权收归框架集中管控**：`AuthProvider` 与配置仅负责声明敏感字段名，所有落盘与送入 LLM 的报文/状态快照统一经过 `EvidenceRedactor` 脱敏，杜绝社区适配器各自实现导致漏脱敏。

### 3.3 `agents/` & `skills/`（Layer 2）：受控 Agent 运行时、Skill 联邦与三层门禁
- **双层正交状态机 + `state.json` 断点续跑**：
  - **`RunOrchestrator` & `StateStore`**：管控全局流水线，并将每步状态持久化至 `reports/<run_id>/state.json`（记录当前阶段、三层门禁状态、已完成用例、重试/补测计数与下一步动作）。在 `WAIT_USER` 人工卡点或进程意外中断后，支持通过 `specgavel resume <run_id>` 断点续跑。
  - **`CaseStateMachine`（单用例层）**：在 `SUITE_EXECUTION` 内按用例粒度独立流转。单个用例命中 `PRODUCT_BUG` 时仅终止该用例自身并输出 `BugReport`，不截断其余用例；`DATA_ISSUE` 仅重跑该单用例（最多 2 次）；`SCRIPT_ISSUE` 输出胶水层 Patch Diff 挂起待批；多用例连续触发 `ENV_ISSUE` 达阈值时全局熔断进入 `ENV_BLOCKED`。
- **`ToolGateway` + `PolicyEngine`（受控工具网关与权限矩阵）**：
  - Agent 不得直接越权操作数据库、环境或修改契约文件，所有能力经 `ToolGateway` 路由并由 `PolicyEngine` 按阶段裁决（允许 / 拒绝 / 需人工审批）。例如：诊断阶段允许自动查询只读日志与重置隔离测试主体，但严禁写 `contracts/`、`oracles/` 或关闭高等级缺陷。
- **轻量 6-Skill 联邦（`skills/`）**：
  - 将测试专业方法沉淀为 `01_requirement` / `02_design` / `03_data` / `04_execution` / `05_diagnosis` / `06_regression` 六个轻量技能包（每个包含 `SKILL.md` 与 Pydantic 输入/输出 Schema，避免过早堆砌冗杂模板）。
- **三层质量门禁 Hooks 与防空转收敛判据**：
  - **输入质量门禁（`Pre-Analysis` / `Pre-Execution`）**：规约无歧义、完整测试向量三哈希锁定、`PREFLIGHT_CHECK` 通过；
  - **执行质量门禁（`Pre-Case` / `Post-Case` / `On-Failure`）**：主体隔离、全量原始抓包与基准状态采集、归因不越权；
  - **交付质量门禁（`Before-Delivery`）**：规则覆盖完整、状态/Oracle 校验完备、证据完整且无未决阻断缺陷；
  - **防空转判据**：除最大迭代轮数外，若**连续迭代未带来有效规则覆盖率提升**，强制终止自主循环并交由人工处理。
- **双层独立裁判（Deterministic Gate + `IndependentVerifier`）**：
  - **第一层（确定性门禁，零成本零幻觉）**：代码自动校验每条 `rule_id` 覆盖率、是否包含底层状态/Oracle 校验、契约三哈希完整性。
  - **第二层（`IndependentVerifier`，上下文隔离）**：屏蔽生成阶段对话上下文，仅消费「`SpecContract` + `BaselineContext` + 脱敏 `RawHttpTrace` + `StateDiff`」，重点审计复杂业务约束遗漏与逻辑等价漏洞。

### 3.4 `evidence/`：交付证据包与度量
- 每次执行在 `reports/<run_id>/` 输出不可篡改的标准化证据包（`manifest.json` 含三份契约哈希、`preflight.json`、`raw_traces/` 含原始报文/基准上下文与状态 Diff、`coverage.json`、`deterministic_audit.json`、`verifier_audit.md`、`triage_summary.json`、`bug_reports/`）。
- `specgavel metrics` 统计：**需求/规则覆盖率、有效缺陷发现率、误报率、平均定位时间（MTTD）、回归验证周期、按原因分类的人工介入次数、证据完整度**。

---

## 四、建议开源仓库目录（SpecGavel）

```text
specgavel/                          # 开源项目根目录（SpecGavel）
├── pyproject.toml                  # 依赖 pytest, httpx, tenacity, pydantic, sqlalchemy, redis, schemathesis
├── specgavel.yaml                  # 全局配置（Layer 1/2 开关、重试与熔断阈值、脱敏键、异步轮询超时）
├── contracts/                      # 物理只读：完整测试向量契约（*.contract.yaml）
├── oracles/                        # 物理只读：复杂计算/并发不变量纯 Python Oracle 函数
├── spec_graph/                     # Layer 2: Spec 解析、TestVector 生成与 Git Diff 影响面分析
├── skills/                         # Layer 2: 轻量 6-Skill 联邦 (01_requirement ~ 06_regression)
├── harness_guard/                  # Layer 1: Pre-flight 门禁、三哈希锁、主体/主键隔离、StateObserver、集中脱敏
├── agents/                         # Layer 2: RunOrchestrator (state.json)、ToolGateway/Policy、Hooks、CaseStateMachine
├── plugins/                        # 可扩展插件（如 schemathesis_fuzz_plugin.py）
├── evidence/                       # Layer 1: EvidenceBundle 打包器、BugReport 回归状态机、度量统计
├── examples/                       # 开箱即用 Demo（1: 纯 Layer 1 pytest 接入示例；2: 促销满减+并发抢券完整端到端）
└── cli.py                          # CLI: init / preflight / verify-contract / run / resume / regress / metrics
```

---

## 五、开源落地的 6 个关键设计取舍

1. **为什么要分 Layer 1（纯 Harness）与 Layer 2（受控 Agent 运行时）？**
   开源用户最怕一上来就被迫跑一条耗时耗 Token 的多 Agent 流水线，日常 CI 回归也需要 100% 可复现。把确定性 Harness 做成零 LLM 依赖的独立底座，让手写测试或外部 AI 生成的用例都能直接挂接门禁、防改预期与证据包；同时把 Layer 2 建成带 `state.json`、`PolicyEngine` 与轻量 Skill 的受控运行时，兼顾日常回归稳定性与新需求自主收敛。
2. **为什么必须锁定“完整测试向量 + 纯函数 Oracle”，而不仅是“预期结果”？**
   只锁结果不锁输入，Agent 仍可通过修改造数或请求参数“凑通过”；复杂比例分摊与并发不变量硬塞进 YAML 会造出畸形 DSL。只有“前置+输入+常规 YAML 断言+只读纯函数 Oracle”组合，才能兼顾防作弊与表达力。
3. **为什么采用“轻量 Skill（`SKILL.md` + Schema）”而不是重型 7 文件模板？**
   早期为 6 个 Skill 各自维护 7 套独立文档/评估集会产生高昂维护成本。起步期统一由 `SKILL.md` 规范流程、代码内 Pydantic Schema 约束输入输出、共享 Layer 1 工具执行，等闭环跑稳后再按需补齐 Skill 评估集。
4. **为什么用“主体/主键追踪隔离”替代全表 `run_id` 计数？**
   外部被测服务不会为了测试框架去改数据库表结构加 `run_id`。通过分配独立测试主体并在抓包中提取业务主键回查状态，才能在真实并发环境中做到零串扰。
5. **为什么把状态机拆成 `RunOrchestrator` 与 `CaseStateMachine`？**
   单用例的 Bug 停手与数据重试属于用例级生命周期，不能因为 1 个用例发现 Bug 就中止整套回归，也不能因为 1 个用例数据脏了就重跑 50 个已通过用例。
6. **如何兼顾不同公司的基建差异？**
   通过标准 Python `Protocol`（`AuthProvider`、`SubjectAllocator`、`StateObserver`）暴露扩展点：框架内置 Bearer Token、同步 SQLAlchemy/Redis、异步有界轮询及只读 API 降级模板，并由框架集中完成脱敏与取证，扩展实现只需聚焦业务查询本身。
