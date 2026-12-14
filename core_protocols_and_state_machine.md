# SpecGavel 核心接口契约（Protocol）与双层状态机规范

> 本文档是 [open_source_evaluation_and_framework_design.md](open_source_evaluation_and_framework_design.md) 的工程契约定稿，按**“Layer 1 确定性 Harness 底座 + Layer 2 多 Agent 编排”**设计，彻底解决半个预言机、信息盲区、并发串扰、状态粒度混淆与脱敏分散等问题。

---

## 一、完整预言机契约 Schema（`spec_graph/` & `contracts/` & `oracles/`）

为了彻底堵住“修改预期凑通过”和“偷偷改输入参数凑通过”，`SpecGavel` 锁定的不是孤立的断言值，而是完整的 **`TestVectorContract`（前置条件 + 业务输入约束 + 常规断言 / 纯函数 Oracle）**，并与 `pytest` 胶水脚本物理分离。

### 1.1 Pydantic v2 Schema 定义

```python
from __future__ import annotations

from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, Field


class AmbiguityStatus(str, Enum):
    CLEAR = "clear"
    NEEDS_CLARIFICATION = "needs_clarification"


class RuleSpec(BaseModel):
    """单条结构化业务规则（Spec 最小可追踪单元）。"""
    rule_id: str = Field(..., pattern=r"^RULE-[A-Z0-9_-]+$")
    title: str
    condition: str
    action: str
    constraints: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(..., min_length=1)
    target_operations: list[str] = Field(default_factory=list)
    high_risk: bool = Field(default=False, description="高风险规则默认强制触发 LLM 独立语义审计")
    ambiguity_status: AmbiguityStatus = AmbiguityStatus.CLEAR
    clarification_questions: list[str] = Field(default_factory=list)


class SpecContract(BaseModel):
    """编译并锁定后的规约契约。"""
    spec_id: str
    version: str
    source_files: list[str]
    openapi_ref: str | None = None
    rules: list[RuleSpec] = Field(..., min_length=1)


class AssertionOperator(str, Enum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    CONTAINS = "contains"
    REGEX = "regex"
    DELTA_EQ = "delta_eq"
    EXISTS = "exists"


class ContractAssertion(BaseModel):
    """声明式常规断言（显式声明需要采集的状态目标 targets）。"""
    assertion_id: str
    source_rule_id: str
    target_layer: Literal["http_response", "state_diff", "async_state"]
    targets: list[str] = Field(default_factory=list, description="需要 StateObserver 采集的实体/表名，如 ['promo_ledger']")
    path: str
    operator: AssertionOperator
    expected: Any
    eventual_timeout_sec: float | None = None


class InputVectorSpec(BaseModel):
    """锁定的关键业务输入约束，防止胶水脚本通过改输入来迎合预期。"""
    operation: str = Field(..., description="如 POST /api/v1/orders")
    actor_role: str = "buyer"
    concurrency: int = Field(default=1, ge=1, description=">1 表示并发抢占/幂等压测场景")
    business_params: dict[str, Any] = Field(
        default_factory=dict,
        description="锁定的关键业务数值与组合（动态 ID 用 ${seed.xxx} 占位，禁止在胶水层擅改业务数值）",
    )


class TestVectorContract(BaseModel):
    """完整测试向量契约：前置基线 + 业务输入 + 预期断言 / 纯函数 Oracle。"""
    case_id: str
    source_rule_ids: list[str] = Field(..., min_length=1)
    baseline_targets: list[str] = Field(default_factory=list, description="需要采集的基准实体，如 ['skus', 'coupons']")
    preconditions: dict[str, Any] = Field(default_factory=dict, description="前置基准条件描述与种子需求")
    input_vector: InputVectorSpec
    assertions: list[ContractAssertion] = Field(default_factory=list)
    oracle_ref: str | None = Field(default=None, description="复杂计算/并发不变量绑定的只读纯函数，如 oracles/promo_split.py:verify_split")


class ContractSuiteFile(BaseModel):
    """对应物理只读文件 contracts/<suite>.contract.yaml。"""
    spec_id: str
    vectors: list[TestVectorContract] = Field(..., min_length=1)


class ContractHashes(BaseModel):
    """三合一防篡改哈希清单：防止仅改 expected 而不改 spec_sha256 绕过检查。"""
    spec_sha256: str
    contract_file_sha256: dict[str, str]  # {relative_path: sha256}
    oracle_file_sha256: dict[str, str]    # {relative_path: sha256}
```

### 1.2 纯函数 Oracle 协议（解决复杂分摊与并发不变量）

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class OracleVerdict:
    passed: bool
    source_rule_id: str
    reason: str
    details: dict[str, Any]


@runtime_checkable
class OracleFunction(Protocol):
    """
    只读纯函数 Oracle 协议（存放于 oracles/*.py 并受 SHA-256 锁定）：
    - 严禁发起网络请求或写数据库；
    - 仅基于 Harness 采集的客观事实（全量报文、前置基准、写后状态 Diff）给出确定性裁决。
    """
    def __call__(
        self,
        traces: list[dict[str, Any]],
        baseline: dict[str, Any],
        state_diff: dict[str, Any],
    ) -> OracleVerdict:
        ...
```

### 1.3 完整契约示例（`contracts/promo.contract.yaml`）

```yaml
spec_id: SPEC-PROMO-2026-01
vectors:
  - case_id: test_promo_exact_threshold
    source_rule_ids: [RULE-PROMO-001]
    baseline_targets: [skus, promo_rules]
    preconditions:
      sku_price_cents: 20000
      promo_threshold_cents: 20000
      promo_discount_cents: 3000
    input_vector:
      operation: POST /api/v1/orders
      actor_role: buyer
      concurrency: 1
      business_params:
        sku_id: "${seed.eligible_sku_id}"
        quantity: 1
        coupon_ids: []
    assertions:
      - assertion_id: AST-001
        source_rule_id: RULE-PROMO-001
        target_layer: http_response
        targets: []
        path: $.status_code
        operator: eq
        expected: 200
      - assertion_id: AST-002
        source_rule_id: RULE-PROMO-001
        target_layer: http_response
        targets: []
        path: $.body.payable_amount
        operator: eq
        expected: 17000
      - assertion_id: AST-003
        source_rule_id: RULE-PROMO-001
        target_layer: state_diff
        targets: [promo_ledger]
        path: $.changes.promo_ledger.inserted_count
        operator: eq
        expected: 1

  - case_id: test_coupon_concurrent_grab_10_to_1
    source_rule_ids: [RULE-COUPON-CONCURRENCY-002]
    baseline_targets: [coupon_pools]
    preconditions:
      coupon_remaining_stock: 1
    input_vector:
      operation: POST /api/v1/coupons/grab
      actor_role: buyer
      concurrency: 10
      business_params:
        pool_id: "${seed.limited_pool_id}"
    oracle_ref: oracles/coupon_concurrency.py:verify_single_winner
```

---

## 二、双层正交状态机设计（`agents/` & `harness_guard/`）

将状态机拆分为**外层 `RunOrchestrator`（管全局流水线）**与**内层 `CaseStateMachine`（管单用例执行、重试、Bug 停手与待批收集）**，彻底消除单用例状态绑架整套测试集的问题。

### 2.1 外层 `RunOrchestrator`（全局流水线）

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> PREFLIGHT_CHECK : specgavel run / regress

    PREFLIGHT_CHECK --> ENV_BLOCKED : 探活失败 (Exit Code 2)
    PREFLIGHT_CHECK --> SPEC_ANALYSIS : run 模式环境就绪
    PREFLIGHT_CHECK --> REGRESSION_SCOPE : regress 模式环境就绪

    SPEC_ANALYSIS --> WAIT_USER : 存在歧义需要澄清
    WAIT_USER --> SPEC_ANALYSIS : 人工确认澄清
    SPEC_ANALYSIS --> CONTRACT_LOCK : 规约无歧义

    REGRESSION_SCOPE --> CONTRACT_LOCK : 关联 OPEN 缺陷与 Git Diff 圈选向量

    CONTRACT_LOCK --> CASE_BUILD : 锁定三合一哈希 (Spec/Contract/Oracle)
    CASE_BUILD --> SUITE_EXECUTION : 生成或校验 pytest 胶水脚本

    SUITE_EXECUTION --> ENV_BLOCKED : 全局环境熔断 (连续 ENV_ISSUE 超阈值)
    SUITE_EXECUTION --> GLOBAL_AUDIT : 全部用例执行结束 (单用例独立收口)

    GLOBAL_AUDIT --> WAIT_USER : 存在 SCRIPT_ISSUE 待批 Patch 或待确认漏测风险
    WAIT_USER --> SUITE_EXECUTION : 人工批准胶水 Patch 且三哈希校验通过
    GLOBAL_AUDIT --> CASE_BUILD : 确定性或语义审计发现漏测 (回环 <= 2)
    GLOBAL_AUDIT --> EVIDENCE_SEALED : 审计收敛完成且更新缺陷回归状态

    ENV_BLOCKED --> [*]
    EVIDENCE_SEALED --> [*]
```

### 2.2 内层 `CaseStateMachine`（单用例粒度生命周期）

```mermaid
stateDiagram-v2
    [*] --> CASE_PENDING
    CASE_PENDING --> CASE_RUNNING : 分配独立主体并核验三哈希
    CASE_RUNNING --> CASE_PASSED : 断言与纯函数 Oracle 全通过
    CASE_RUNNING --> CASE_TRIAGING : 断言/Oracle/执行失败

    CASE_TRIAGING --> CASE_RUNNING : DATA_ISSUE (重置该主体数据, 重试 <= 2)
    CASE_TRIAGING --> CASE_RUNNING : ENV_ISSUE (单用例退避重试 <= 1)
    CASE_TRIAGING --> ENV_CIRCUIT_SIGNAL : ENV_ISSUE 重试耗尽 (上报全局熔断计数)
    CASE_TRIAGING --> CASE_PATCH_PENDING : SCRIPT_ISSUE (生成胶水 Patch Diff, 不阻断其他用例)
    CASE_TRIAGING --> CASE_BUG_CONFIRMED : PRODUCT_BUG (立即停止本用例, 生成 BugReport)
    CASE_TRIAGING --> CASE_NEEDS_HUMAN : DATA_ISSUE 重试耗尽

    CASE_PASSED --> [*]
    CASE_PATCH_PENDING --> [*]
    CASE_BUG_CONFIRMED --> [*]
    CASE_NEEDS_HUMAN --> [*]
    ENV_CIRCUIT_SIGNAL --> [*]
```

### 2.3 双层状态机硬护栏规则

| 护栏规则 | 执行位置 | 硬性行为 |
|---|---|---|
| **回归必过体检** | `RunOrchestrator` | `regress` 模式必须先过 `PREFLIGHT_CHECK`，禁止绕过门禁直接进入业务回归 |
| **三哈希零容忍** | `CONTRACT_LOCK` / `CASE_RUNNING` / `WAIT_USER` 后 | 校验 `spec_sha256`、`contract_file_sha256`、`oracle_file_sha256`；胶水 Patch 命中 `contracts/` 或 `oracles/` 直接拒绝应用 |
| **单用例 Bug 不截断全局** | `CaseStateMachine` | 用例 A 确认 `PRODUCT_BUG` 后立即锁定报告并退出本用例，用例 B~Z 继续执行，单次运行暴露全部已知缺陷 |
| **关联环境熔断** | `SUITE_EXECUTION` | 单个用例 `ENV_ISSUE` 退避重试 1 次；同一批次累计 >= 3 个独立用例触发 `ENV_CIRCUIT_SIGNAL`，外层立即熔断至 `ENV_BLOCKED` |
| **双层独立审计** | `GLOBAL_AUDIT` | 先跑零成本 **Deterministic Audit**（规则覆盖率=100%、状态检查比例、三哈希未篡改）；再按配置对 `high_risk` 规则或全量规则跑上下文隔离的 `IndependentVerifier` |

---

## 三、Harness 扩展协议（`harness_guard/`）

所有扩展协议采用 `@runtime_checkable` `typing.Protocol`，并且**脱敏权统一收归框架 `EvidenceRedactor`**，插件只管声明敏感键和采集原始数据。

### 3.1 `AuthProvider` 与 `SubjectAllocator`（主体隔离协议）

```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class AuthContext:
    role: str
    actor_id: str
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    query_params: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class AuthProvider(Protocol):
    """鉴权与敏感键声明协议。"""

    def check_health(self) -> tuple[bool, str]:
        """Pre-flight 体检：验证主凭证与签发通道可用。"""
        ...

    def get_auth_context(self, role: str, actor_id: str) -> AuthContext:
        """为具体隔离主体（actor_id）获取或签发鉴权上下文。"""
        ...

    def redacted_keys(self) -> set[str]:
        """声明需由框架 EvidenceRedactor 集中掩码的 Header/JSON 字段名（小写）。"""
        ...


@dataclass(frozen=True)
class AllocatedSubject:
    """为单条用例分配的并发安全测试主体与种子引用。"""
    actor_id: str
    tenant_id: str | None = None
    seeds: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class SubjectAllocator(Protocol):
    """主体与种子分配协议：不依赖外部系统表结构存在 run_id 字段。"""

    def allocate(self, run_id: str, case_id: str, preconditions: dict[str, Any]) -> AllocatedSubject:
        """为当前用例分配独立账号/租户/前置商品或库存种子。"""
        ...

    def release(self, subject: AllocatedSubject) -> None:
        """用例结束或 DATA_ISSUE 重置时回收/清理该主体测试数据。"""
        ...
```

### 3.2 `StateObserver` Protocol（业务主键精准追踪 + 基线事实 + 异步/无库降级）

```python
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable


class ObserverMode(str, Enum):
    DB_DIRECT = "db_direct"
    READONLY_API = "readonly_api"
    BLACKBOX_HTTP = "blackbox_http"


@dataclass(frozen=True)
class CorrelationScope:
    """基于主体与业务主键的精准观测范围（彻底避免全表 count 并发串扰）。"""
    run_id: str
    case_id: str
    actor_id: str
    tenant_id: str | None = None
    correlation_keys: dict[str, Any] = field(default_factory=dict)  # 如 {"order_id": "ORD-9981", "pool_id": "POOL-1"}


@dataclass(frozen=True)
class StateSnapshot:
    """原始状态快照（脱敏由 Harness 统一执行，Adapter 只需返回真实查询结果）。"""
    captured_at_ms: int
    mode: ObserverMode
    entities: dict[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class StateDiff:
    scope: CorrelationScope
    baseline: StateSnapshot           # 前置基准实体（如 sku 原价、券规则），供独立裁判算账
    before: StateSnapshot             # 写目标操作前快照
    after: StateSnapshot              # 写目标操作后快照
    changes: dict[str, dict[str, Any]]  # {"promo_ledger": {"inserted_count": 1, "inserted": [...], "updated": [...]}}
    settled: bool = True


@runtime_checkable
class StateObserver(Protocol):
    """状态观测协议（支持主键精准过滤、基准读取、异步轮询、无库降级）。"""

    @property
    def mode(self) -> ObserverMode:
        ...

    def ping(self) -> tuple[bool, str]:
        ...

    def capture_baseline(self, scope: CorrelationScope, baseline_targets: list[str]) -> StateSnapshot:
        """采集前置基准事实（如商品原价、库存余量、优惠规则），消除独立裁判信息盲区。"""
        ...

    def capture_before(self, scope: CorrelationScope, targets: list[str]) -> StateSnapshot:
        """按 scope.actor_id 与 scope.correlation_keys 精准采集写前快照。"""
        ...

    def capture_after(
        self,
        scope: CorrelationScope,
        targets: list[str],
        eventual_timeout_sec: float = 0.0,
    ) -> StateSnapshot:
        """按主键精准采集写后快照；>0 时启动有界异步轮询等待（tenacity）。"""
        ...

    def compute_diff(
        self,
        scope: CorrelationScope,
        baseline: StateSnapshot,
        before: StateSnapshot,
        after: StateSnapshot,
    ) -> StateDiff:
        """生成附带 inserted_count / updated / deleted 摘要的标准化 StateDiff。"""
        ...
```

### 3.3 集中式脱敏与主键提取配置（`specgavel.yaml` 示例片段）

```yaml
harness:
  redaction:
    global_sensitive_keys: [password, secret, token, authorization, mobile, id_card]
    mask_pattern: "***REDACTED***"
  correlation_extractors:
    - jsonpath: "$.body.data.order_id"
      key_name: "order_id"
    - jsonpath: "$.body.order_id"
      key_name: "order_id"
```

---

## 四、`EvidenceBundle` 与度量模型（`evidence/`）

所有写入磁盘与送入 LLM `IndependentVerifier` / `FailureTriage` 的数据均经过集中式 `EvidenceRedactor` 处理。

### 4.1 核心数据结构（Pydantic v2）

```python
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, Field


class TriageQuadrant(str, Enum):
    ENV_ISSUE = "ENV_ISSUE"
    DATA_ISSUE = "DATA_ISSUE"
    SCRIPT_ISSUE = "SCRIPT_ISSUE"
    PRODUCT_BUG = "PRODUCT_BUG"


class InterventionReason(str, Enum):
    SPEC_AMBIGUITY = "spec_ambiguity"
    CONTRACT_CHANGE = "contract_change"
    SCRIPT_PATCH_APPROVAL = "script_patch_approval"
    HIGH_RISK_DECISION = "high_risk_decision"


class BugStatus(str, Enum):
    OPEN = "OPEN"
    VERIFIED_FIXED = "VERIFIED_FIXED"
    REOPENED = "REOPENED"


class RawHttpTrace(BaseModel):
    trace_id: str
    run_id: str
    case_id: str
    actor_id: str
    timestamp: datetime
    method: str
    url: str
    request_headers: dict[str, str]
    request_body: Any = None
    status_code: int
    response_headers: dict[str, str]
    response_body: Any = None
    latency_ms: float


class AssertionEvaluation(BaseModel):
    assertion_id: str
    case_id: str
    source_rule_id: str
    passed: bool
    actual_value: Any
    expected_value: Any
    evidence_ref: str


class OracleEvaluation(BaseModel):
    oracle_ref: str
    case_id: str
    source_rule_id: str
    passed: bool
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class DeterministicAuditResult(BaseModel):
    """零 LLM 成本的确定性审计结果。"""
    passed: bool
    rule_coverage_rate: float
    uncovered_rule_ids: list[str] = Field(default_factory=list)
    rules_without_state_or_oracle: list[str] = Field(default_factory=list)
    tampered_files: list[str] = Field(default_factory=list)


class VerifierFinding(BaseModel):
    """IndependentVerifier（LLM 语义审计）结论。"""
    severity: Literal["blocker", "warning", "info"]
    source_rule_id: str
    finding_type: Literal["missing_rule_coverage", "weak_assertion", "missing_state_check", "logic_mismatch", "consistent"]
    detail: str


class TriageRecord(BaseModel):
    case_id: str
    source_rule_ids: list[str]
    quadrant: TriageQuadrant
    deterministic_hit: str | None = None
    retry_count: int = 0
    patch_diff_path: str | None = None
    summary: str


class BugReport(BaseModel):
    bug_id: str
    run_id: str
    status: BugStatus = BugStatus.OPEN
    source_rule_id: str
    case_id: str
    title: str
    repro_trace_id: str
    baseline_snapshot_ref: str | None = None
    state_diff_summary: dict[str, Any] = Field(default_factory=dict)
    verified_in_run_id: str | None = None


class EvidenceBundle(BaseModel):
    """reports/<run_id>/manifest.json 完整索引模型。"""
    run_id: str
    mode: Literal["run", "regress"]
    spec_id: str
    hashes: dict[str, Any]  # 对应 ContractHashes
    git_commit: str | None = None
    preflight_passed: bool
    raw_traces: list[RawHttpTrace] = Field(default_factory=list)
    assertion_results: list[AssertionEvaluation] = Field(default_factory=list)
    oracle_results: list[OracleEvaluation] = Field(default_factory=list)
    deterministic_audit: DeterministicAuditResult | None = None
    verifier_findings: list[VerifierFinding] = Field(default_factory=list)
    triage_records: list[TriageRecord] = Field(default_factory=list)
    bug_reports: list[BugReport] = Field(default_factory=list)
    interventions: dict[InterventionReason, int] = Field(default_factory=dict)


class MetricsSnapshot(BaseModel):
    total_runs: int
    rule_coverage_rate: float
    valid_bug_rate: float
    false_positive_rate: float
    avg_mttd_seconds: float
    avg_regression_cycle_seconds: float
    interventions_by_reason: dict[InterventionReason, int]
    evidence_completeness_rate: float
```

### 4.2 证据包落盘目录约定（`reports/<run_id>/`）

| 文件/目录 | 对应模型 | 生成时机 |
|---|---|---|
| `manifest.json` | `EvidenceBundle`（含三合一哈希与索引） | `INIT` 创建，`EVIDENCE_SEALED` 封存 |
| `preflight.json` | `AuthProvider.check_health` + `StateObserver.ping` | `PREFLIGHT_CHECK` |
| `raw_traces/*.json` | 集中脱敏后的 `RawHttpTrace` + `StateDiff`（含 `baseline`） | `SUITE_EXECUTION` |
| `coverage.json` | `AssertionEvaluation` + `OracleEvaluation` 按规则聚合 | `SUITE_EXECUTION` 结束后 |
| `deterministic_audit.json` | `DeterministicAuditResult` | `GLOBAL_AUDIT`（第一层） |
| `verifier_audit.md` | `VerifierFinding` 渲染报告 | `GLOBAL_AUDIT`（第二层） |
| `triage_summary.json` | `TriageRecord` 列表 | `CASE_TRIAGING` 汇总 |
| `bug_reports/*.json` | `BugReport` | `PRODUCT_BUG` / 回归核验更新 |
| `state.json` | `RunCheckpointState`（断点续跑与三层门禁状态） | 每个状态跳转与用例完结时持久化 |

---

## 五、Layer 2 受控 Agent 运行时契约（Runtime Control Plane）

在 Layer 1 确定性底座之上，Layer 2 提供可断点恢复、权限受控、带防空转收敛机制的 Agent 运行时控制面，明确区分：**Agent 决定下一步 → Skill 指导怎么做 → ToolGateway 执行受限动作 → Harness 校验门禁并落盘状态**。

### 5.1 `RunCheckpointState` 与 `StateStore`（`state.json` 断点续跑）

```python
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable
from pydantic import BaseModel, Field


class QualityGateStatus(BaseModel):
    """三层质量门禁状态快照。"""
    input_gate: Literal["PENDING", "PASSED", "FAILED"] = "PENDING"      # Spec 清晰度 + 三哈希锁 + Pre-flight
    execution_gate: Literal["PENDING", "PASSED", "FAILED"] = "PENDING"  # 隔离执行 + 全量原始抓包 + 归因合规
    delivery_gate: Literal["PENDING", "PASSED", "FAILED"] = "PENDING"   # 规则覆盖 + 状态校验 + 证据完整 + 高危缺陷阻断


class ConvergencePolicy(BaseModel):
    """自主收敛与防空转停止策略。"""
    max_iterations: int = 3
    min_coverage_gain_per_round: float = 0.01  # 单轮规则覆盖增量低于阈值记为无有效增益
    max_no_gain_streak: int = 2                # 连续无有效增益轮数达到上限即强制停止


class RunCheckpointState(BaseModel):
    """持久化于 reports/<run_id>/state.json，支持 WAIT_USER 审批或中断后 resume。"""
    run_id: str
    mode: Literal["run", "regress"]
    spec_id: str
    current_stage: str
    status: Literal["RUNNING", "WAITING_USER", "BLOCKED", "COMPLETED", "ABORTED"]
    completed_stages: list[str] = Field(default_factory=list)
    quality_gates: QualityGateStatus = Field(default_factory=QualityGateStatus)
    completed_case_ids: list[str] = Field(default_factory=list)
    pending_patch_cases: list[str] = Field(default_factory=list)
    iteration_round: int = 0
    last_rule_coverage_rate: float = 0.0
    no_gain_streak: int = 0
    evidence_refs: list[str] = Field(default_factory=list)
    next_action: str = ""
    updated_at: datetime


@runtime_checkable
class StateStore(Protocol):
    """断点状态存储协议。"""

    def save(self, state: RunCheckpointState) -> None:
        ...

    def load(self, run_id: str) -> RunCheckpointState:
        ...
```

### 5.2 `ToolGateway` & `PolicyEngine`（工具网关与权限矩阵）

Agent 不得直接读写数据库、发未受控请求或直接修改文件，所有能力必须通过 `ToolGateway` 调用，并先经 `PolicyEngine` 按当前阶段裁决。

```python
from __future__ import annotations

from enum import Enum
from typing import Any, Protocol, runtime_checkable


class PolicyDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_HUMAN_APPROVAL = "require_human_approval"


@runtime_checkable
class PolicyEngine(Protocol):
    """分阶段动作权限裁决器。"""

    def authorize(self, stage: str, actor_role: str, tool_name: str, args: dict[str, Any]) -> PolicyDecision:
        ...


@runtime_checkable
class ToolGateway(Protocol):
    """Agent 访问 Layer 1 确定性工具的唯一受控入口。"""

    def invoke(self, stage: str, actor_role: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """先经 PolicyEngine 校验权限，再路由到实际工具并记录审计轨迹。"""
        ...
```

| 操作类型（Tool） | `SPEC_ANALYSIS` | `CASE_BUILD` | `SUITE_EXECUTION` / `TRIAGING` | `GLOBAL_AUDIT` |
|---|---|---|---|---|
| 读取 Spec / OpenAPI / 只读日志 / `raw_traces` | `ALLOW` | `ALLOW` | `ALLOW` | `ALLOW` |
| 分配/重置隔离测试主体（`SubjectAllocator`） | `DENY` | `DENY` | `ALLOW`（`DATA_ISSUE <= 2`） | `DENY` |
| 生成或修改 `pytest` 胶水脚本 | `DENY` | `ALLOW` | `REQUIRE_HUMAN_APPROVAL`（`SCRIPT_ISSUE` Patch） | `ALLOW`（补测回环） |
| 修改 `contracts/*.contract.yaml` 或 `oracles/*.py` | `REQUIRE_HUMAN_APPROVAL`（锁定前） | `DENY` | `DENY`（硬拦截） | `DENY`（硬拦截） |
| 关闭高等级 `BugReport`（`VERIFIED_FIXED`） | `DENY` | `DENY` | `DENY` | `ALLOW`（仅回归复测全过时）或 `REQUIRE_HUMAN_APPROVAL` |

### 5.3 三层质量门禁 `QualityHook` 与轻量 6-Skill 联邦

```python
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, runtime_checkable


class HookPhase(str, Enum):
    PRE_ANALYSIS = "pre_analysis"       # 注入领域规范与历史经验
    POST_DESIGN = "post_design"         # 输入门禁：校验向量完整、规则全绑定
    PRE_EXECUTION = "pre_execution"     # 执行门禁：Pre-flight + 三哈希校验
    POST_EXECUTION = "post_execution"   # 采集全量报文与状态 Diff
    ON_FAILURE = "on_failure"           # 触发四象限归因与权限校验
    BEFORE_DELIVERY = "before_delivery" # 交付门禁：覆盖、状态校验、证据完整、高危缺陷阻断


@runtime_checkable
class QualityHook(Protocol):
    """确定性生命周期钩子（禁止在 Hook 内部偷偷放宽预期或跳过校验）。"""
    phase: HookPhase

    def run(self, context: dict[str, Any]) -> tuple[bool, list[str]]:
        """返回 (是否通过门禁, 阻断/告警原因列表)。"""
        ...


@dataclass(frozen=True)
class SkillSpec:
    """轻量 Skill 包契约（skills/<id>_<name>/SKILL.md + Pydantic Schema）。"""
    skill_id: str        # 如 "01_requirement", "05_diagnosis"
    skill_md_path: str   # 技能步骤、约束与正反示例
    allowed_tools: list[str]
```

- **轻量 6-Skill 联邦目录约定**：
  `skills/01_requirement/`、`02_design/`、`03_data/`、`04_execution/`、`05_diagnosis/`、`06_regression/`，每个目录只保留 `SKILL.md`（工作流与约束）及可选的脚本/示例，输入输出校验统一复用 `specgavel` 核心 Pydantic Schema，避免起步阶段陷入 40 余份冗余配置文件的维护泥潭。

---

## 六、核心防线自检清单（对抗性验证）

1. **能不能靠改测试数据或输入参数凑通过？**
   不能。`TestVectorContract` 把 `preconditions` + `input_vector.business_params` + `assertions` + `oracle_ref` 一体化锁进只读文件，`PolicyEngine` 在执行与归因阶段对 `contracts/` 与 `oracles/` 硬拒绝写入。
2. **能不能靠修改断言文件本身而不改 `SpecContract` 绕过锁定？**
   不能。`ContractHashes` 同时锁定 `spec_sha256`、`contract_file_sha256` 与 `oracle_file_sha256`。
3. **独立裁判会不会因为请求里只有 ID 而算不出业务是否正确？**
   不会。`StateObserver.capture_baseline` 会采集关联基准实体（如原价、优惠规则、初始库存）随 `StateDiff` 一并交付。
4. **并发执行会不会因全表计数互相污染？**
   不会。采用 `SubjectAllocator` 独立主体 + 响应报文自动抽取业务主键回查 `CorrelationScope`，不依赖外部系统表里存在 `run_id` 字段。
5. **1 条用例发现 Bug 会不会导致其他 49 条用例没跑完？**
   不会。`CaseStateMachine` 单用例独立停手取证，全局由 `RunOrchestrator` 统一汇总所有缺陷与待批 Patch，并持久化到 `state.json` 支持断点续跑。
6. **Agent 补测会不会陷入无效空转烧 Token？**
   不会。`ConvergencePolicy` 在最大轮数外额外检查连续无覆盖率增益（`no_gain_streak >= max_no_gain_streak`），无增益立即停机交由人工介入。
