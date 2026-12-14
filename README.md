# SpecGavel

**SpecGavel** 是一个面向服务端接口与业务规则的 **确定性 Test Harness 底座（Layer 1） + 受控 AI Agent 运行时（Layer 2）** 开源测试框架。

它定位为构建在 `pytest` / `httpx` / `requests` / `Pydantic` / `schemathesis` 生态之上的**质量护栏与自主收敛编排层**，核心解决 AI 自主测试中的六个真实工程难题：
1. **堵住“改断言或改输入凑通过”**：将前置基准条件、关键业务输入向量、声明式断言与纯 Python Oracle 函数物理分离并施加三合一 SHA-256 防篡改锁；
2. **打破“生成者兼任唯一裁判”**：采用零成本确定性审计门禁 + 上下文隔离的独立语义裁判（`IndependentSemanticVerifier`），裁判仅消费原始规约与客观脱敏证据包；
3. **支持零 LLM Key 独立运行**：Layer 1 确定性底座与内置离线规则编译器（`RuleBasedFallbackProvider`）无需外部大模型 Key 即可完整运行，CI 日常回归稳定且可复现；
4. **解决真实服务端的并发状态串扰**：不依赖外部业务库存在 `run_id` 字段，改用主体分配（`SubjectAllocator`）+ 响应业务主键提取（`CorrelationScope`）精准回查状态，并支持无直连库时的只读 API 降级与异步轮询；
5. **双层正交状态机与断点续跑**：外层 `RunOrchestrator` 管理全局流水线与 `state.json` 持久化（支持 `resume`）；内层 `CaseStateMachine` 按单用例独立推进，发现缺陷立即取证停手但不截断其余规则执行；
6. **受控工具网关与三层质量门禁**：通过 `ToolGateway`、`PolicyEngine` 权限矩阵、三层 `QualityHook`s 与防空转收敛策略约束 Agent 行为，保证结论可审计、可追溯。

---

## 一、开源评估与 Build vs. Reuse 边界

在设计之初，SpecGavel 对四类现有开源项目进行了能力边界评估，避免重复造轮子：

| 开源类别 | 代表项目 | 复用/借鉴边界 |
|---|---|---|
| **Spec 契约 Fuzz 类** | `schemathesis`、`restler-fuzzer`、`EvoMaster` | 复用 OpenAPI 边界变异与 5xx 崩溃探测思想（内置 `OpenApiFuzzPlugin`），补齐自然语言业务规则与状态落盘校验 |
| **声明式 YAML 执行器** | `tavern`、`venom`、`hurl` | 复用 `pytest` / HTTP 执行生态，避免把复杂计算硬塞进 YAML 变成畸形 DSL；复杂计算下沉到只读纯 Python Oracle |
| **流量录制回放类** | `keploy` | 仅作补充回归手段，不依赖线上历史流量即可在需求阶段做 Spec 驱动验证 |
| **单 Agent 自愈原型** | `LLM + OpenAPI -> pytest` 模板 | 吸取“单 Agent 自审自改导致假绿”的反面教训，引入完整预言机锁、三权分立角色隔离与 Test Harness 硬护栏 |

---

## 二、总体架构（双层双核五层模型）

SpecGavel 明确区分四类角色边界：**Agent** 决定下一步做什么 → **Skill** 指导怎么做 → **ToolGateway** 提供受控确定性能力 → **Harness** 管理状态持久化（`state.json`）、权限策略（`PolicyEngine`）、三层质量门禁（`Hooks`）与客观证据收口。

```mermaid
flowchart TB
    subgraph Inputs["标准输入层"]
        I1["需求 Markdown / OpenAPI 3.x"]
        I2["本地 Git Diff / 历史 bug_reports"]
        I3["已锁定的契约与纯函数 Oracle (contracts / oracles)"]
    end

    subgraph Layer2["Layer 2：受控 Agent 运行时与轻量 6-Skill 联邦（可插拔）"]
        R1["6-Skill 联邦: 01需求 / 02设计 / 03数据 / 04执行 / 05诊断 / 06回归"]
        R2["RunOrchestrator + StateStore (state.json 断点续跑 & 防空转判据)"]
        R3["ToolGateway + PolicyEngine (分阶段权限矩阵 + 人工审批门)"]
        R4["三层质量门禁 Hooks (输入门禁 / 执行门禁 / Before-Delivery 交付门禁)"]
        R5["IndependentSemanticVerifier (上下文隔离语义裁判)"]
    end

    subgraph Layer1["Layer 1：确定性 Harness 核心底座（零 LLM 可独立运行）"]
        H1["Pre-flight Gate (所有模式必经体检 / ENV_BLOCKED)"]
        H2["Complete Oracle Lock (测试向量 + 断言 + 纯函数 Oracle 三哈希锁)"]
        H3["主体/主键隔离 + 基准与写后状态观测 (StateObserver)"]
        H4["HTTP Hook 全量原始抓包 + 集中式脱敏 (EvidenceRedactor)"]
        H5["CaseStateMachine (单用例重试/熔断) & Deterministic Audit Gate"]
        H6["Evidence Bundle 打包器与度量器 (evidence)"]
    end

    subgraph OSS_Base["复用的开源基础设施"]
        B1["pytest / unittest + requests / httpx"]
        B2["Pydantic v2 + PyYAML + Click"]
        B3["SQLite / SQLAlchemy / 只读 API 观测"]
        B4["OpenAPI Boundary Fuzz (schemathesis 兼容)"]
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

## 三、核心设计机制详解

### 3.1 完整预言机契约与三合一防篡改锁
仅锁定断言期望值（`expected`）存在“半个预言机”漏洞——Agent 仍可通过悄悄修改请求输入或前置造数来迎合预期。SpecGavel 将规约与测试向量物理分离为三类受保护资产：
1. **`SpecContract`（`spec.yaml`）**：由 `RuleSpec` 构成，每条规则拆解为 `condition`、`action`、`constraints`、`acceptance`、`target_operations`、`high_risk` 与歧义状态（`ambiguity_status`）。
2. **`TestVectorContract`（`contracts/*.contract.yaml`）**：成对锁定 `preconditions`（前置基准要求）、`input_vector`（锁定操作、并发度 `concurrency` 与关键业务参数）、`baseline_targets` / `state_targets`（显式声明观测对象）、`assertions`（声明式断言）与 `oracle_ref`。
3. **只读纯函数 Oracle（`oracles/*.py`）**：针对“多商品比例分摊”“10 并发抢 1 券仅 1 次成功且库存归零”等复杂计算或并发不变量，实现 `OracleFunction` 协议（只读接收 `traces`、`baseline`、`state_diff`，禁止发起网络请求或写库）。

`ContractHashes` 同时锁定 `spec_sha256`、`contract_file_sha256` 与 `oracle_file_sha256`。在运行前、每次单用例执行前及脚本修复审批后都会执行三哈希核验，任意文件被未授权修改即抛出 `ContractTamperError`。

### 3.2 双层正交状态机与断点续跑（`state.json`）

- **外层 `RunOrchestrator`（全局流水线）**：
  - `run`、`regress` 与 `resume` 三种入口**强制首先经过 `PREFLIGHT_CHECK`**，环境探活失败直接退出（Exit Code `2` = `ENV_BLOCKED`）；
  - 每次阶段跃迁与单用例完成均原子持久化 `reports/<run_id>/state.json`（`RunCheckpointState`），在需求歧义（`SPEC_AMBIGUITY`）或胶水补丁审批（`SCRIPT_PATCH_APPROVAL`）暂停于 `WAIT_USER`（Exit Code `3`）后，可通过 `specgavel resume <run_id> --approve` 跳过已完成用例断点续跑；
  - `regress` 模式联动 `OPEN`/`REOPENED` 历史缺陷与 `Git Diff` 命中的规则范围，全部复测通过后经 `ToolGateway` 核准更新缺陷为 `VERIFIED_FIXED`。

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> PREFLIGHT_CHECK : run / regress / resume
    PREFLIGHT_CHECK --> ENV_BLOCKED : 探活失败 (Exit Code 2)
    PREFLIGHT_CHECK --> SPEC_ANALYSIS : run 环境就绪
    PREFLIGHT_CHECK --> REGRESSION_SCOPE : regress 环境就绪

    SPEC_ANALYSIS --> WAIT_USER : 存在歧义 (Exit Code 3)
    WAIT_USER --> SUITE_EXECUTION : resume --approve
    SPEC_ANALYSIS --> CONTRACT_LOCK : 规约清晰
    REGRESSION_SCOPE --> CONTRACT_LOCK : 圈选未关闭缺陷与 Git Diff 影响面

    CONTRACT_LOCK --> CASE_BUILD : 三合一 SHA-256 锁定与 PRE_EXECUTION 门禁
    CASE_BUILD --> SUITE_EXECUTION : 执行 TestVectorContract

    SUITE_EXECUTION --> WAIT_USER : 存在 SCRIPT_ISSUE 待批胶水补丁
    SUITE_EXECUTION --> ENV_BLOCKED : 全局环境熔断 (累计 ENV_ISSUE 达阈值)
    SUITE_EXECUTION --> GLOBAL_AUDIT : 全部用例独立收口

    GLOBAL_AUDIT --> EVIDENCE_SEALED : 确定性与隔离语义审计完成并封存证据包
    ENV_BLOCKED --> [*]
    EVIDENCE_SEALED --> [*]
```

- **内层 `CaseStateMachine`（单用例粒度生命周期）**：
  - `PRODUCT_BUG`：立即停手当前用例并封存 `BugReport`，**不阻断同批次其余规则继续暴露更多缺陷**；
  - `DATA_ISSUE`：仅针对该隔离主体重置并有限重试（默认 `max_data_retries = 2`），耗尽转 `CASE_NEEDS_HUMAN`；
  - `ENV_ISSUE`：单用例退避重试（默认 `max_env_retries = 1`），若多用例连续触发 `ENV_CIRCUIT_SIGNAL` 达到阈值（默认 `3`），触发全局熔断；
  - `SCRIPT_ISSUE`：标记为 `CASE_PATCH_PENDING`，汇总结束后交人工审批。

### 3.3 主体/业务主键隔离与 `StateObserver`
- **不假设外部业务库存在 `run_id` 字段**：`SubjectAllocator` 为单用例分配独立主体（`actor_id` / `tenant_id` / 隔离种子），`HarnessHttpClient` 从请求参数与响应体按 `correlation_extractors` 自动提取 `order_id`、`pool_id` 等业务主键写入 `CorrelationScope`，避免并发压测下全表计数串扰。
- **前置基准事实（`capture_baseline`）**：在写操作前采集商品原价、促销门槛、券库存池等基准数据并随 `StateDiff` 一起写入证据包，确保独立裁判与纯函数 Oracle 能自己算清业务账。
- **三种状态观测模式**：
  - `DB_DIRECT`（内置 `SqliteStateObserver`，含 SQL 标识符白名单校验与异步轮询）；
  - `READONLY_API`（内置 `ReadonlyApiStateObserver`，面向禁止直连数据库的生产/测试环境，通过只读 HTTP 对账接口完成 `baseline`/`before`/`after` 采集与 `eventual_timeout_sec` 异步轮询）；
  - `BLACKBOX_HTTP`（内置 `NoopStateObserver` 纯黑盒模式）。

### 3.4 集中式脱敏与双层独立裁判
- **集中式安全脱敏（`EvidenceRedactor`）**：`AuthProvider.redacted_keys()` 与 `specgavel.yaml` 的 `global_sensitive_keys`（默认含 `password`、`secret`、`token`、`authorization`、`mobile`、`id_card`、`api_key`、`x-api-key`）由框架集中管控。所有写入 `raw_traces/*.json`、`bug_reports/*.json` 与 `manifest.json` 的 HTTP 报文及数据库状态 Diff 均统一掩码为 `***REDACTED***`。
- **双层独立裁判**：
  1. **`DeterministicAuditGate`**：零 LLM 成本校验规则覆盖率（`run` 模式对齐全量规约，`regress` 模式对齐圈选范围）、状态/Oracle 校验占比及三哈希完整性；
  2. **`IndependentSemanticVerifier`**：上下文完全隔离（屏蔽用例构建过程），仅对比 `SpecContract` 与脱敏 `EvidenceBundle`，拦截高风险规则下的“仅检查状态码”等弱断言。

### 3.5 受控运行时控制面（`ToolGateway` + `PolicyEngine` + `QualityHook` + 6-Skill）
- **分阶段权限矩阵（`DefaultPolicyEngine`）**：

| 工具动作 | `SPEC_ANALYSIS` | `CASE_BUILD` | `SUITE_EXECUTION` / `CASE_TRIAGING` | `GLOBAL_AUDIT` |
|---|---|---|---|---|
| `read_spec` / `read_traces` | `ALLOW` | `ALLOW` | `ALLOW` | `ALLOW` |
| `allocate_subject` / `reset_subject` | `DENY` | `DENY` | `ALLOW`（受重试预算约束） | `DENY` |
| `patch_glue_script` | `DENY` | `ALLOW` | `REQUIRE_HUMAN_APPROVAL`（命中 `contracts/` 或 `oracles/` 直接 `DENY`） | `ALLOW` |
| `modify_contract` / `modify_oracle` | `REQUIRE_HUMAN_APPROVAL` | `DENY` | `DENY` | `DENY` |
| `close_bug` | `DENY` | `DENY` | `DENY` | `regression_verified=True` 时 `ALLOW`，否则人工审批 |

- **三层质量门禁（`HookRegistry`）**：`POST_DESIGN`（`InputSpecHook` 输入门禁）、`PRE_EXECUTION`（`PreExecutionGateHook` 执行门禁）与 `BEFORE_DELIVERY`（`BeforeDeliveryGateHook` 交付门禁）。
- **防空转收敛策略（`ConvergenceTracker`）**：除 `max_iterations` 上限外，若连续 `max_no_gain_streak` 轮覆盖率增量低于 `min_coverage_gain_per_round`，立即停止自主循环。
- **轻量 6-Skill 联邦（`skills/`）**：`01_requirement`、`02_design`、`03_data`、`04_execution`、`05_diagnosis`、`06_regression`，每个目录通过 `SKILL.md` 定义阶段步骤与允许工具，由 `discover_skills()` 统一加载并复用核心 Pydantic Schema。

### 3.6 标准化证据包与度量体系（`evidence/`）
每次运行在 `reports/<run_id>/` 输出完整可追溯产物：
- `manifest.json`（`EvidenceBundle` 总索引与三合一哈希）
- `state.json`（`RunCheckpointState` 断点与工具审计日志）
- `preflight.json`（环境体检报告）
- `raw_traces/<case_id>.json`（集中脱敏的原始 HTTP 报文与 `baseline`/`before`/`after`/`changes` 状态 Diff）
- `coverage.json`（按 `source_rule_id` 聚合的断言与 Oracle 结果）
- `deterministic_audit.json` & `verifier_audit.md`（双层审计结论）
- `triage_summary.json` & `bug_reports/<bug_id>.json`（四象限归因与缺陷报告）

`specgavel metrics` 汇总输出 `MetricsSnapshot`：规则覆盖率、有效缺陷率、误报率、平均定位耗时（MTTD）、回归周期、按原因分类的人工介入次数与证据完整度。

---

## 四、快速开始（零 API Key 即可运行）

### 1. 运行全量单元测试与端到端 Demo 验证

```bash
# 运行全部 18 项单元与端到端测试（含促销满减与 10 并发抢 1 券修复回归闭环）
python3 -m unittest discover -s tests -v

# 运行独立零配置 Layer 1 极简示例
python3 -m examples.layer1_minimal.demo_run
```

### 2. 初始化工作区与离线编译锁定

```bash
# 1) 初始化项目目录
python3 -m specgavel.cli init --dir ./my_service_test

# 2) 零 Key 离线把 Markdown 需求编译为 SpecContract 与 TestVectorContract
python3 -m specgavel.cli compile \
  --req ./my_service_test/requirements.md \
  --offline \
  --config ./my_service_test/specgavel.yaml

# 3) 计算并生成三合一 SHA-256 契约锁文件
python3 -m specgavel.cli verify-contract \
  --config ./my_service_test/specgavel.yaml \
  --write-lock ./my_service_test/contract_hashes.json
```

### 3. 运行内置促销满减 & 并发抢券 Mock 服务（可选）

```bash
# 终端 1：启动带只读对账接口与可切换竞态缺陷的 Mock 服务端
PROMO_DEMO_BUG_MODE=race_condition python3 -m examples.promo_demo.mock_server

# 终端 2：执行体检、测试、度量与修复回归
python3 -m specgavel.cli preflight --config specgavel.yaml
python3 -m specgavel.cli run --config specgavel.yaml
python3 -m specgavel.cli regress --config specgavel.yaml
python3 -m specgavel.cli metrics --config specgavel.yaml
```

### 4. 切换真实大模型（可选）

在 `specgavel.yaml` 将 `llm.provider` 改为 `"openai_compatible"` 并配置对应环境变量即可：

```yaml
llm:
  provider: "openai_compatible"
  base_url: "https://api.openai.com/v1"
  model: "gpt-4o-mini"
  api_key_env: "SPECGAVEL_LLM_API_KEY"
```

```bash
export SPECGAVEL_LLM_API_KEY="sk-..."
python3 -m specgavel.cli compile --req requirements.md --openapi openapi.yaml --config specgavel.yaml
```

---

## 五、CLI 命令参考

| 命令 | 说明 |
|---|---|
| `specgavel init` | 初始化工作区（`specgavel.yaml`、`requirements.md`、`contracts/`、`oracles/`、`reports/`） |
| `specgavel compile` | 编译 Markdown 需求与 OpenAPI 规约为 `SpecContract` 与只读 `TestVectorContract`（支持 `--offline`） |
| `specgavel preflight` | 运行环境体检门禁（HTTP 网关、鉴权凭证、`StateObserver`；失败退出码 `2`） |
| `specgavel verify-contract` | 计算、导出（`--write-lock`）或核验（`--hashes-file`）三合一 SHA-256 契约锁 |
| `specgavel run` | 执行双层状态机并生成 `reports/<run_id>/` 标准化证据包（支持 `--hashes-file` 防篡改校验） |
| `specgavel resume <run_id>` | 从 `reports/<run_id>/state.json` 恢复挂起（`WAIT_USER`）或中断的运行（支持 `--approve`） |
| `specgavel regress` | 必经 Pre-flight 后，联动 `OPEN` 缺陷与 `--since-commit` Git Diff 复测并关闭已修复缺陷 |
| `specgavel fuzz` | 基于 OpenAPI 3.x 生成边界/异常变异请求，探测服务端 5xx 崩溃 |
| `specgavel metrics` | 汇总跨批次规则覆盖率、有效缺陷率、证据完整度与人工介入统计 |

---

## 六、扩展协议与仓库结构

业务团队可通过 `specgavel.yaml` 的 `adapters` 段直接指定自定义 `"module.path:ClassName"` 实现，遵循 `@runtime_checkable` `typing.Protocol`（定义于 [specgavel/harness_guard/protocols.py](specgavel/harness_guard/protocols.py)）：
- `AuthProvider`：环境探活、多角色/隔离主体鉴权注入、敏感键声明
- `SubjectAllocator`：隔离主体与种子数据分配、回收
- `StateObserver`：支持 `DB_DIRECT`、`READONLY_API`、`BLACKBOX_HTTP` 及异步最终一致性轮询
- `OracleFunction`：只读纯函数复杂业务与并发不变量校验
- `LLMProvider`：自定义结构化 JSON 推理后端

```text
SpecGavel/
├── pyproject.toml                  # 项目元数据与依赖定义
├── specgavel.yaml                  # 全局配置（LLM / Adapters / Orchestrator / Harness）
├── open_source_evaluation_and_framework_design.md  # 开源评估与架构设计文档
├── core_protocols_and_state_machine.md             # 核心 Protocol 与双层状态机规范
├── specgavel/
│   ├── models.py                   # Pydantic v2 核心模型
│   ├── config.py                   # 配置加载与校验
│   ├── cli.py                      # 9 个 CLI 子命令入口
│   ├── spec_graph/                 # Spec/Contract 加载与 Git Diff 影响面分析
│   ├── harness_guard/              # Layer 1: Pre-flight、三哈希锁、隔离、StateObserver、脱敏、工厂
│   ├── agents/                     # Layer 2: 双层状态机、state.json、Policy/ToolGateway、Hooks、Skill 运行时
│   ├── plugins/                    # OpenAPI Boundary Fuzz 插件
│   └── evidence/                   # EvidenceBundle 打包与 Metrics 聚合
├── skills/                         # 轻量 6-Skill 联邦规范（01_requirement ~ 06_regression）
├── examples/
│   ├── layer1_minimal/             # 零 LLM、零外部数据库依赖的 Layer 1 极简示例
│   └── promo_demo/                 # 促销满减 + 10 并发抢 1 券完整端到端 Demo
└── tests/                          # 单元、状态机、控制面、安全不变量与端到端测试套件
```
