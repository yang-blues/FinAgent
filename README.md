# FinAgent

> 面向金融业务场景的多助理 Agent 学习项目。

FinAgent 不是「一个大模型 + 一堆提示词」的对话 Demo，而是一次关于**金融场景下哪些事必须由代码保证、不能交给模型决定**的工程实践：主助理负责理解意图并分派，投研 / 行情 / 交易三个子助理各管一段；任何会产生副作用的操作，都要先过确定性合规核查、人工审批和一次性票据三道闸门，最后才允许落库。

项目定位为**开源学习与交流用途**。账户、产品、订单、撮合均为本地模拟数据，行情来自公开接口，法规与基金语料仅用于检索验证。

---

## 目录

- [项目背景与设计目标](#项目背景与设计目标)
- [核心能力](#核心能力)
- [核心设计](#核心设计)
- [典型业务流程](#典型业务流程)
- [项目目录结构](#项目目录结构)
- [技术栈与运行环境](#技术栈与运行环境)
- [项目运行](#项目运行)
- [测试与验证](#测试与验证)
- [后续规划](#后续规划)
- [免责声明](#免责声明)

---

## 项目背景与设计目标

金融业务里的用户请求跨度很大：查一条基金合同条款、看一眼当前持仓、下一笔买单，三件事对系统的要求完全不同。把它们塞进同一个 Agent 的同一个 system prompt 里，会出现几类绕不过去的问题：

| 问题           | 单 Agent 的困境                                                                | FinAgent 的取向                                          |
| -------------- | ------------------------------------------------------------------------------ | -------------------------------------------------------- |
| **职责边界**   | 「查费率要保留原文引用」和「下单前必须确认三要素」规则互相打架，提示词越写越长 | 按业务边界拆成主助理与三个子助理，各自只拿自己该有的工具 |
| **流程控制**   | 模型可能「忘记」合规、跳过审批，也可能被提示词注入绕过                         | 合规做成图里的**强制节点**，由条件边触发，模型没有选择权 |
| **身份与权限** | 让模型生成 `user_id`，猜错或串号就等于操作他人账户                             | 身份从 `configurable` 注入，工具签名里根本不暴露这个参数 |
| **风险与幂等** | 模型重试一次就是重复下单；「请勿重复提交」只是话术                             | 强制幂等键 + 数据库唯一索引 + 一次性合规票据             |
| **可恢复性**   | 审批要等人，进程不能一直挂着                                                   | Checkpoint 持久化 + `interrupt()` / `Command(resume)`    |
| **可观测性**   | 出问题时只能翻聊天记录                                                         | 请求、工作流、LLM、工具逐层打点，可回溯、可评测          |

因此本项目的目标不是「让 Agent 更聪明」，而是把**职责分离、策略与执行分离、风险分级、有限重试、失败隔离、人工介入、状态隔离、可恢复执行**这些工程约束，落到具体的节点、条件边、注册表和 SQL 上。

---

## 核心能力

以下均为仓库中已实现的能力：

- **金融研究与问答**：以自适应 RAG 子图检索基金合同、招募说明书、定期报告与法规条文，答案强制带 `[序号]` 引用；检索不到依据时明确回答「未检索到相关依据」，而不是凭印象补内容。
- **市场行情信息查询**：通过 MCP 工具查询 A 股个股实时行情与三大指数；通过本地只读工具查询持仓、可用资金、产品要素与历史订单。行情源不可用时如实告知，不编造数字。
- **交易辅助与合规检查**：支持下单、撤单、调仓三类写操作；先由纯代码规则引擎做投资者适当性、起购金额、可用资金、单日限额与集中度校验，再从合规法规库取证，检索失败按「证据不足」拒绝。
- **人工审批与工作流恢复**：合规通过后签发一次性票据并 `interrupt()` 挂起；`/chat` 返回审批卡片，`/approval` 携带 `yes/no` 恢复；恢复后可再次中断，也可正常结束。
- **RAG 知识检索**：dense 向量 + BM25 双路召回、加权 RRF 融合、可选 MMR 重排；投研库与合规库使用两套独立参数。
- **Agent 工程化与可观测性**：工具策略注册与执行拦截、有限重试与指数退避、异常转错误回执、父子图状态隔离、PostgreSQL Checkpoint、Langfuse 请求级 Trace。

> 交易撮合为**本地模拟**（`place_order` 中直接写库），未接入任何券商或真实资金通道。

---

## 核心设计

### 5.1 多 Agent 职责划分与协作

**问题**：一个提示词同时约束「引用原文」「只报实时数据」「下单前确认三要素」，模型容易顾此失彼，也无法限制它拿到不该拿的工具。

**思路**：按业务边界划分职责，并且用**工具清单**而不是提示词来界定能力边界。

**实现**：`graph_fin/agent_assistant.py` 定义四个助理；`graph_fin/base_data_model.py` 用 Pydantic 模型定义 `ToResearchAssistant` / `ToMarketAssistant` / `ToTradeAssistant` / `CompleteOrEscalate`。`route_primary_assistant` 读取 `tool_calls[0]["name"]` 做**确定性路由**，不解析模型说了什么。

| 助理                       | 职责                                     | 可用工具                                    |
| -------------------------- | ---------------------------------------- | ------------------------------------------- |
| 主助理 `primary_assistant` | 意图理解、寒暄、简单条款查询、结构化委派 | `lookup_fund_knowledge`、`get_product_info` |
| 投研 `research`            | 产品条款、费率、合同、研报问答           | `lookup_fund_knowledge` + 交还              |
| 行情 `market`              | 实时行情、持仓、账户、历史订单           | MCP 行情工具 + 只读本地工具 + 交还          |
| 交易 `trade`               | 下单 / 撤单 / 调仓                       | 只读核对工具 + 写工具 + 合规 + 审批         |

主助理另外绑定了三个结构化委派工具（`ToResearchAssistant` / `ToMarketAssistant` / `ToTradeAssistant`），它们不执行业务，只用于表达「把任务交给谁」。

一个刻意的约束：交易助理**不挂行情工具**。代码注释说明了原因——一旦给了行情工具，「用户问行情就交还主助理」这条规则永远不会触发，模型会自己查完了事，星形路由形同虚设。让「超出能力」变成可判定的事实，比在提示词里叮嘱有效。

**价值**：职责边界由代码保证；新增业务领域时只需新增一个子图和对应的委派模型，主助理不用改。

### 5.2 工作流编排与状态管理

**问题**：多轮对话里，合规中间态、审批结论、历史摘要如果都堆在一个大 State 里，子图会看到不该看的东西，模型也可能在后续轮次里改掉它。

**思路**：父图是**最小共享总线**，子图各有**私有 schema**，中间做一次显式翻译。

**实现**（`graph_fin/state.py`）：

- `State`：`messages`（消息总线）、`user_profile`（每轮重查的用户画像）、`summary`（压缩后的历史摘要）。
- `ChildState`：投研 / 行情子图只有 `messages`。
- `TradeState`：把 `compliance_decision`、`compliance_evidence`、`compliance_warnings`、`approval_decision` 全部封在交易子图内部。

`wrapper_nodes.create_wrapper` 进子图时只传 `messages`，出子图时只回传 `messages`。因此合规证据不会污染父图；`user_profile` 与 `summary` 只注入主助理 prompt，不进子图 schema。

用户画像由 `get_user_profile_node` 每轮重新查库写入，不放在 State 里让模型「回忆」——风险等级回忆错了就是适当性事故。记忆压缩（`memory.py`）在 token 超过阈值时才触发，且会保证 `tool_calls` 与 `ToolMessage` 成对完整，不压缩半截工具调用。

**价值**：状态隔离带来两件事——子图可以独立编译、独立挂 Checkpoint；敏感中间状态不会在父图里残留。

### 5.3 工具策略管理与风险分级

**问题**：把超时、重试次数写死在业务工具里，改一次要动几十处；而所有工具一视同仁地重试，对下单这类操作是危险的。

**思路**：**策略与执行分离**。工具只声明自己做什么，怎么做由注册表决定。

**实现**（`tools/runtime/`）：

- `policy.py`：`ToolPolicy(tool_type, timeout, max_attempts, retryable)`，构造时强校验——`SENSITIVE` 不允许重试，禁止重试的工具 `max_attempts` 必须为 1。
- `registry.py`：`ToolPolicyRegistry` 按工具名注册，重复注册抛 `KeyError`；`SAFE` 与 `SENSITIVE` 集合若出现同名工具直接报冲突；按名称去重后统一注册。
- 当前策略：`SAFE`（只读）超时 30s、最多 3 次、可重试；`SENSITIVE`（写）超时 30s、最多 1 次、禁止重试。
- `tools_handler.py` 把注册表交给 `ToolInterceptor`，再通过 `ToolNode(wrap_tool_call=..., awrap_tool_call=...)` 挂进图里，对业务工具零侵入。

**价值**：加一个工具只需决定它属于哪一级，不必复制重试代码；风险等级是集中的、可审计的配置，而不是散落的 if。

### 5.4 工具执行可靠性

**问题**：外部接口超时、网络闪断、参数非法、并发里某个工具失败——这些情况若无统一处理，轻则整轮对话崩掉，重则把 `interrupt()` 这类控制流异常吞成一条普通错误。

**思路**：有限重试 + 指数退避 + 异常转换 + 失败隔离，全部收在拦截器里。

**实现**（`tools/runtime/interceptor.py`，同步与异步两路）：

| 机制       | 行为                                                                                                                 |
| ---------- | -------------------------------------------------------------------------------------------------------------------- |
| 重试白名单 | 仅 `TimeoutError` / `ConnectionError` 触发重试，其余异常立即结束                                                     |
| 指数退避   | `cap = min(0.5 × 2^(attempt-1), 4.0)`，再取 `uniform(0, cap)` 抖动，避免并发重试同步撞车                             |
| 超时       | 异步路径用 `asyncio.wait_for` 按策略超时；同步路径当前无超时保护                                                     |
| 控制流保护 | `GraphBubbleUp`（含人工审批中断）原样上抛，绝不转成工具消息；`asyncio.CancelledError` 同样穿透，`finally` 仍记录耗时 |
| 异常转换   | 其余异常与重试耗尽，转成 `status="error"` 的 `ToolMessage`，保留 `tool_call_id` 与 `name`                            |
| 失败隔离   | 单个工具的错误回执只对应该工具自己，不影响同批次其他并发工具                                                         |
| 耗时记录   | `finally` 中无论成功、失败、取消都记录 `duration_ms`                                                                 |

异常转换下沉到拦截器后，`ToolNode` 侧显式设置 `handle_tool_errors=False`。这一点很关键：若由 `ToolNode` 内层兜底转换，拦截器看到的就是「正常返回」，重试会完全失效。

**价值**：工具失败不再打断整个对话，模型能拿到带正确 ID 的错误回执自行调整；同时人工审批中断不会被误当成工具失败。

### 5.5 合规检查与人工审批

这是本项目最核心的设计，约束分布在**三个层级**，任何一层单独失效都不至于放行错误交易。

**问题**：不能让模型自己判断「这笔要不要合规」，也不能把「确认一下」当成安全边界——确认与执行之间存在重放、篡改和参数漂移的空间。

**实现**：

1. **路由层强制**（`graph_fin/route_fin.py`）：`route_after_trade_assistant` 检测到写工具调用，无条件跳转到 `compliance_check` 节点。模型连「要不要合规」这个选择都没有。

2. **规则引擎 + 取证**（`graph_fin/compliance.py`）：`evaluate_rules` 是纯代码判定，产出 `pass` / `block` / `insufficient_evidence` 三态——风险等级匹配、起购金额、可用资金、单日限额、集中度提示。合规常量集中在 `tools/fin_schema.py`。随后从**合规法规库**检索证据，检索失败一律按「证据不足」拒绝（fail-closed）。LLM 只负责把结构化判定改写成给用户看的两三句话，失败就退回模板文本，不参与判定。

3. **票据 + 人工审批**（`graph_fin/ticket.py`、`build_child_graph.py`）：只有 `pass` 才签发一张 `status='issued'` 的票据并进入 `approval_node`。票据落 PostgreSQL，按 `thread_id` 归属、有效期 300 秒，签发前会吊销该会话未核销的旧票。审批用 `interrupt()` 挂起，`yes` 才放行到写工具，`no` 补一条拒绝回执退回交易助理。

4. **函数级兜底**（`tools/fin_tools.py`）：每个写工具第一行调用 `consume_ticket`，一条 `UPDATE ... RETURNING` 同时完成「校验」与「作废」，并核对动作、标的、金额三要素。没有票、票过期、参数对不上，直接拒绝下单并写审计。这是唯一绕不过去的层级——即使路由写错、即使人误批了，也下不了单。

此外还有两条硬规则：`user_id` 从 `configurable` 注入（工具签名里没有这个参数，取不到就抛 `PermissionError`）；每次写操作必须带 `client_order_id` 幂等键，数据库上有唯一索引兜底。

前端审批卡片展示的是**依据、告警、票据有效期**，而不是让用户盲批一个动作。

**价值**：合规判定可复现、可审计；审批被绕过、参数被篡改、请求被重放，都有代码级兜底。

### 5.6 Checkpoint 与中断恢复

**问题**：人工审批可能间隔很久，服务不能一直挂着等；恢复时必须准确回到中断点，且不能把上一笔交易的状态带进来。

**实现**：

- `main.py` 的 lifespan 创建 `AsyncPostgresSaver`，主图与三个子图都携带同一个 checkpointer 编译。`thread_id` 作为会话标识，由 `/chat` 请求传入并写入 `configurable`。
- 子图独立编译，因此各自有独立的 checkpoint 命名空间，交易子图的合规中间态不会串到别的子图。
- `approval_node` 用 `interrupt()` 挂起；`/chat` 在流结束后通过 `aget_state(config, subgraphs=True)` 检查中断，并从**子图状态**里取出 `compliance_evidence` 来组装审批卡片（`api/routes.py`）。
- `/approval` 先检查该线程是否确实存在待处理中断，没有则返回 HTTP 409；有则用 `Command(resume=decision)` 恢复，继续以 SSE 输出。恢复后若再次触发中断，会返回新的审批卡片；否则以 `event:done` 结束。

> `wrapper` 闭包引用了 `child_graph`，这是子图能被 LangGraph 识别为 subgraph、进而让 `subgraphs=True` 挖到子图状态的前提。若把 wrapper 改成不持有子图引用的实现，审批卡片会静默丢失合规证据。

**价值**：等待人工期间不占用进程；恢复基于持久化状态而非内存；同一 `thread_id` 的多轮会话可连续推进。

### 5.7 RAG 检索流程

**问题**：静态条款和时效性信息不能走同一条检索路径；检索不到依据时，模型容易「补」一个看似合理的答案。

**实现**（`rag_graph/rag_subgraph.py`）：自适应 RAG 子图先用结构化输出把问题路由到「知识库 / 联网」，知识库路径依次是**混合检索 → 文档相关性评级 → 无合格文档则改写查询（最多 2 次）→ 仍无结果转联网兜底 → 生成**。生成环节强制每个结论标注 `[序号]` 引用，上下文为空时直接回答「未检索到相关依据」。子图被包成 `lookup_fund_knowledge` 工具供主助理与投研助理调用。

`search/hybrid_retriever.py` 走原生 pymilvus：dense（HNSW / IP）与 BM25 双路召回 → 加权 RRF 融合 → 可选 MMR 重排 → 阈值过滤 → 按 pk 一次性回查正文，避免大文本在节点间传递。`search/retriever_config.py` 提供两套预设：

| 预设                       | 集合                    | 特点                                                                       |
| -------------------------- | ----------------------- | -------------------------------------------------------------------------- |
| 投研库 `RESEARCH_PRESET`   | `fund_research_v2`      | BM25 权重 2.0，启用 MMR，覆盖散落在多份文档里的相关段落                    |
| 合规库 `COMPLIANCE_PRESET` | `finance_compliance_v2` | BM25 权重 10.0，关闭 MMR（法条要精确定位唯一一条），并强制过滤「现行有效」 |

合规证据检索失败会按「证据不足」拒绝，不会让模型自由发挥。

### 5.8 可观测性设计

**问题**：多 Agent、多子图、多工具并发，出问题只靠日志很难定位是哪一层、哪个节点、哪次 LLM 调用。

**实现**（`observability/` + `llm_model/callbacks.py`）：

- **进程级 Client 单例**：`langfuse_client.py` 提供 `init_langfuse` / `get_langfuse` / `shutdown_langfuse`，在 FastAPI lifespan 里初始化、关闭；配置缺失或初始化异常时返回 `None` 并降级运行，不影响业务启动。
- **请求级 Handler**：`langfuse_callback.py` 每次请求新建一个 `CallbackHandler`，在 SSE 生成器内部创建，保证与图执行处于同一请求生命周期；创建失败返回 `None`，此时不注入 callbacks。
- **Trace 约定**：`/chat` 使用 `run_name="finagent-chat"`、标签 `["finagent","chat"]`；`/approval` 使用 `run_name="finagent-approval"`、标签 `["finagent","approval"]`。两者 `session_id` 都取 `thread_id`，`user_id` 取请求里的 `user_id`。因此**一次会话会产生两条独立 Trace，通过 Session 关联**，而不是合并成一条。
- **模型层监控**：`LLMMonitorCallback` 记录每次 LLM 调用的耗时、成功 / 失败、异常类型与 token 用量；标准库 logging 通过 `untils/log_utils.py` 的 `InterceptHandler` 桥接到 loguru，避免日志分裂。

**价值**：请求、工作流节点、LLM Generation、工具调用都能在同一条 Trace 里归因；Langfuse 全链路禁用时业务无感。

---

## 典型业务流程

### 流程一：普通研究或行情查询

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as /chat
    participant P as 主图
    participant C as 子助理
    participant T as 工具层

    U->>A: POST /chat (message, thread_id, user_id)
    A->>A: 创建请求级 Langfuse Handler
    A->>P: fetch_user_profile → compress_memory
    P->>P: primary_assistant 结构化委派
    P->>C: wrapper 传入消息总线，enter_* 注入行为契约
    C->>T: 调用只读工具（检索 / 行情 / 账户）
    T-->>C: 正常结果，或 status=error 的错误回执
    C->>C: 生成回答（投研答案保留 [序号] 引用）
    C-->>P: 完成或 CompleteOrEscalate
    A-->>U: SSE 逐条 data 事件 → event:done
```

### 流程二：涉及交易操作的审批

```mermaid
flowchart TD
    S["用户提出交易请求"] --> P["主助理 → ToTradeAssistant"]
    P --> E["enter_trade 注入行为契约"]
    E --> T["trade 助理<br/>追问标的 / 方向 / 金额"]
    T -->|"只读核对"| SAFE["get_product_info / get_my_positions / get_my_orders"]
    SAFE --> T
    T -->|"输出写工具调用"| R["route_after_trade_assistant<br/>确定性识别写意图"]
    R -->|"强制"| C["compliance_check<br/>规则引擎 + 法规库取证"]
    C -->|"block / insufficient_evidence"| BACK["补 ToolMessage，助理改方案"]
    BACK --> T
    C -->|"pass：签发一次性票据"| I["approval_node<br/>interrupt 挂起"]
    I --> CARD["/chat 返回审批卡片<br/>依据 / 告警 / 有效期"]
    CARD --> U2["用户确认"]
    U2 -->|"decision=no"| REJ["补拒绝回执 → trade"]
    U2 -->|"decision=yes"| X["trade_sensitive_tools"]
    X --> CONS["写工具第一行<br/>原子核销票据 UPDATE...RETURNING"]
    CONS -->|"核销失败"| REFUSE["拒绝下单 + 写审计"]
    CONS -->|"核销通过"| IDEM["client_order_id 幂等校验"]
    IDEM --> ORDER["落单（本地模拟撮合）+ 写审计"]
    ORDER --> DONE["SSE event:done"]
```

关键点：合规是**节点**不是工具；`block` 与「证据不足」根本不进审批流——给一个不该做的操作弹审批卡片，等于把合规责任转嫁给用户。

### 流程三：工作流中断后恢复

```mermaid
sequenceDiagram
    participant F as 前端
    participant A as /approval
    participant G as LangGraph
    participant CK as PostgreSQL Checkpoint
    participant T as trade 子图

    Note over G,CK: /chat 阶段：interrupt() 持久化状态后挂起
    F->>A: POST /approval (thread_id, user_id, decision)
    A->>G: aget_state 检查待处理中断
    alt 无中断
        G-->>F: HTTP 409
    else 存在中断
        A->>G: astream(Command(resume=decision))
        G->>CK: 按 thread_id 恢复 checkpoint
        CK-->>T: 恢复 trade 子图私有状态
        T->>T: 继续执行工具 / LLM
        alt 再次触发 interrupt
            T-->>F: event:approval（新审批卡片）
        else 流程结束
            T-->>F: SSE 消息 → event:done
        end
    end
```

---

## 项目目录结构

只列出与架构理解相关的目录与文件：

```
FinAgent/
├── main.py                      # FastAPI 入口；lifespan 管理 Langfuse / MCP / Checkpointer / 图
├── api/                         # HTTP 接口与请求模型
│   ├── routes.py                # /chat、/approval（SSE 流式、审批卡片、中断恢复）
│   ├── user_chat_dto.py         # ChatRequest: message / thread_id / user_id
│   └── user_approval_dto.py     # ApprovalRequest: thread_id / user_id / decision(yes|no)
├── graph_fin/                   # 主图与三个子助理子图
│   ├── graph_build.py           # 主图组装（星形路由）
│   ├── route_fin.py             # 主/子图条件边（确定性路由、写意图识别）
│   ├── state.py                 # State 父图总线 / ChildState / TradeState
│   ├── base_data_model.py       # 结构化委派模型与合规判定模型
│   ├── build_child_graph.py     # research / market / trade 子图 + 审批节点
│   ├── wrapper_nodes.py         # 父子图状态翻译层
│   ├── entry_node.py            # 子图入口行为契约
│   ├── assistant.py             # FinAssistant（模型空输出重试）
│   ├── agent_assistant.py       # 四个助理的 prompt 与工具绑定
│   ├── compliance.py            # 合规规则引擎、法规取证、审批卡片
│   ├── ticket.py                # 合规票据签发 / 核销 / 吊销
│   ├── get_user_profile_node.py # 每轮重查用户画像
│   └── memory.py                # 历史对话压缩
├── tools/                       # 工具定义、数据访问与执行策略
│   ├── fin_tools.py             # 金融工具（SAFE 只读 / SENSITIVE 写）
│   ├── fin_db_async.py          # 异步数据访问（SQLAlchemy AsyncSession）
│   ├── fin_schema.py            # DDL / 种子数据 / 合规常量单一来源
│   ├── fin_db.py                # 同步数据层（仅初始化脚本使用）
│   ├── init_fin_db.py           # 建库建表与种子数据脚本
│   ├── tools_handler.py         # ToolNode 组装（挂接执行拦截器）
│   ├── web_search_tool.py       # 联网检索工具
│   └── runtime/                 # 工具策略与执行可靠性
│       ├── policy.py            # ToolType / ToolPolicy
│       ├── registry.py          # ToolPolicyRegistry
│       └── interceptor.py       # 超时 / 有限重试 / 退避 / 异常转换
├── rag_graph/                   # 自适应 RAG 子图（路由/检索/评级/改写/兜底/生成）
├── search/                      # 混合检索器、融合算法、两套检索预设
├── llm_model/                   # LLM 实例、可靠性封装、监控回调、embedding
├── observability/               # Langfuse 进程级 Client 与请求级 Handler
├── fin_mcp_server/              # MCP 行情客户端
├── stock-mcp/                   # 独立的行情 MCP 服务（公开行情接口）
├── documents/                   # Markdown 解析与 Milvus 向量入库
├── untils/                      # 环境配置、日志、异步引擎、数据库配置
├── datas/                       # 语料、检索评测集与语料说明文档
├── test/                        # 单元测试与端到端脚本
└── requirements.txt
```

---

## 技术栈与运行环境

技术栈只是运行环境说明，不是项目重点。以下为仓库中实际使用的组件：

| 层次       | 组件                                                                                     |
| ---------- | ---------------------------------------------------------------------------------------- |
| 语言 / Web | Python 3.11、FastAPI、Uvicorn、SSE（`StreamingResponse`）                                |
| Agent 编排 | LangGraph 1.x（StateGraph、条件边、子图、`interrupt` / `Command`）、LangChain 1.x        |
| 模型       | OpenAI 兼容接口（对话模型 `qwen3.8-max-0902`、embedding `qwen3.7-text-embedding-flash`） |
| 业务数据   | PostgreSQL + SQLAlchemy 2.x 异步会话；Checkpointer 使用 `AsyncPostgresSaver`             |
| 向量检索   | Milvus（`dense` HNSW/IP + `sparse` BM25）、pymilvus                                      |
| 工具接入   | MCP（`langchain-mcp-adapters`）、联网检索                                                |
| 可观测性   | Langfuse（LangChain CallbackHandler）、loguru                                            |
| 测试       | `unittest`（含 `IsolatedAsyncioTestCase`）、`httpx` / `requests` 端到端脚本              |

---

## 项目运行

> **待补充 / 需确认**：仓库当前没有 `.env.example`、`docker-compose.yml`、部署脚本或一键初始化脚本，也没有 `LICENSE` 文件。以下环境配置示例已脱敏，实际端口、库名与凭据请按本地环境调整；部分环节存在配置不一致，已在文末列出。

### 1. 安装依赖

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

`requirements.txt` 未固定 `langfuse` 版本；异步数据层使用 `postgresql+asyncpg` 驱动，请在安装后确认 `asyncpg` / `greenlet` 可用。

### 2. 配置环境变量

在项目根目录创建 `.env`（**不要提交到版本库**）。脱敏示例：

```env
# 模型服务（OpenAI 兼容接口，同时用于 LLM 与 embedding）
QWEN_KEY=<your-api-key>
QWEN_BASE_URL=https://<your-maas-endpoint>/compatible-mode/v1

# LangGraph Checkpoint（psycopg3 连接串，不带 driver 后缀）
POSTGRES_URI=postgresql://<user>:<password>@127.0.0.1:5432/finagent

# 业务数据层（SQLAlchemy 连接串）
FINAGENT_DB_URL=postgresql+psycopg2://<user>:<password>@127.0.0.1:5432/finagent

# 行情 MCP 服务
STOCK_MCP_URL=http://127.0.0.1:8001/mcp

# 联网检索兜底
TAVILY_API_KEY=<your-tavily-key>

# 可观测性（留空即自动禁用，业务不受影响）
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_BASE_URL=https://<your-langfuse-host>
```

`untils/env_utils.py` 还会读取 `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `UNSTRUCTURED_KEY`，但当前主链路未直接使用，属于预留配置项。Milvus 地址 `http://127.0.0.1:19530` 与集合名常量写在 `untils/env_utils.py` 中，不走环境变量。

> **需确认**：`POSTGRES_URI` 供 `main.py` 的 Checkpointer 使用；业务数据层与初始化脚本读取的是 `FINAGENT_DB_URL`，两者连接串格式不同（`postgresql://` 与 `postgresql+psycopg2://`）。当前仓库代码中保留了带默认凭据的连接串，且示例配置里未必包含 `FINAGENT_DB_URL`，部署前请显式配置这两项并移除代码内的默认凭据。

> 若本机配置了全局网络代理，可能需要把 Langfuse 域名加入 `NO_PROXY`，或为 Langfuse 客户端显式配置不走代理的 HTTP 客户端，否则上报会被代理链路破坏。

### 3. 准备外部服务

| 服务                         | 用途                                   | 启动方式                                                      |
| ---------------------------- | -------------------------------------- | ------------------------------------------------------------- |
| PostgreSQL                   | 业务库、合规票据、LangGraph Checkpoint | 自行启动，库名与上面两个连接串一致                            |
| Milvus                       | 投研库 / 合规库向量检索                | 自行启动，默认 `127.0.0.1:19530`                              |
| `stock-mcp`                  | A 股实时行情、指数                     | `cd stock-mcp && python server.py`，默认 `127.0.0.1:8001/mcp` |
| 模型服务 / Langfuse / Tavily | LLM、embedding、观测、联网兜底         | 按各自服务配置；均可缺失或降级                                |

### 4. 初始化业务库

```bash
python tools/init_fin_db.py --create-db
```

脚本会建表并灌入演示账户、产品与持仓（`tools/fin_schema.py`）；也支持 `--export-sql` 导出建表 SQL、`--force` 重建业务表。

### 5. 构建向量知识库

`documents/write_milvus.py` 以多进程方式解析 `datas/md` 下的 Markdown 并写入 Milvus；`datas/md_law` 为法规语料。`datas/语料说明.md` 与 `datas/合规语料说明.md` 记录了语料来源与构成。

> **待补充 / 需确认**：入库脚本使用的集合名来自 `untils/env_utils.py` 的 `COLLECTION_NAME`（`t_collection01`），而在线检索预设（`search/retriever_config.py`）读取的是 `fund_research_v2` 与 `finance_compliance_v2` 两个 v2 集合。仓库中没有提供 v2 集合的构建脚本，因此「如何把现有语料建成线上检索器可用的两个集合」这一步无法从仓库确认，需要维护者补充。

### 6. 启动服务

```bash
uvicorn main:app --reload
```

默认监听 `127.0.0.1:8000`。在 Windows 上若遇到 psycopg3 异步与事件循环不兼容，可用仓库内的测试启动器：

```bash
python -m test.run_server      # 127.0.0.1:8123，使用 SelectorEventLoop
```

启动日志中应看到 `Langgraph初始化成功`。Langfuse 未配置时会打印降级提示，服务仍可启动。

### 7. 调用接口

```bash
# 普通对话（SSE 流式）
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"介绍一下沪深300ETF","thread_id":"demo-thread-001","user_id":"u_1002"}'

# 审批恢复（仅当 /chat 返回 event:approval 后）
curl -X POST http://127.0.0.1:8000/approval \
  -H "Content-Type: application/json" \
  -d '{"thread_id":"demo-thread-001","user_id":"u_1002","decision":"yes"}'
```

`/chat` 逐条返回 `data:` JSON（含 `content`、`node`、`message_type`、`tool_calls`），结束时返回 `event:done`；触发人工审批时返回 `event:approval` 与审批卡片。`/approval` 在无待处理中断时返回 HTTP 409。

演示账户见 `tools/fin_schema.py`（`u_1001` ~ `u_1004`，覆盖 C1 / C3 / C4 / C5 四档风险等级），可用于验证适当性拦截。

---

## 测试与验证

`test/` 下的测试分两类，运行方式不同：

- **`unittest` 单元测试**：多数为纯 mock / 内存桩，不需要外部服务。覆盖的关键设计场景包括：工具策略注册与冲突检测、SAFE 重试成功与耗尽、SENSITIVE 禁止重试、退避延迟上界、异常转错误 `ToolMessage` 后的 ID/名称/状态关联、`GraphBubbleUp` 原样传播、异步取消与耗时日志、并发工具部分失败的失败隔离、ToolNode 集成、FinAssistant 空输出重试、异步数据层与票据生命周期、Checkpoint 命名空间隔离、Langfuse 生命周期与请求级 Handler、`/chat` 与 `/approval` 的 Trace 配置与 Session 关联。
- **脚本式端到端测试**：`test_http_e2e.py`、`test_api_e2e.py`、`test_approval_resume.py`、`test_fin_workflow.py`、`test_sse.py` 等以 `if __name__ == "__main__"` 方式运行，需要服务已启动且 PostgreSQL / Milvus / MCP / 模型服务可用。

示例（从项目根目录运行，保证模块搜索路径正确）：

```bash
python -m unittest test.test_tool_integration
python -m test.test_observability_langfuse
```

> 说明：单元测试验证的是**模块行为与配置注入**，大量用例使用假图与 mock Handler，并不向 Langfuse 云端写入真实 Trace，也不代表端到端业务正确性；脚本式 E2E 才会触达真实服务链路。本 README 不声明测试数量、通过率或性能指标，请以本地实际运行结果为准。
>
> 仓库另有 `datas/eval/检索评测报告.md` 与 `datas/eval/人工抽检表.md`，属于**离线检索质量评测**资料，不是 Agent 端到端效果评测。

---

## 后续规划

以下方向**尚未在代码中实现**，是否与何时推进由维护者决定；列出仅用于区分「已实现」与「计划」：

- 补充 `.env.example`、容器编排与外部服务一键启动脚本，统一 `POSTGRES_URI` 与 `FINAGENT_DB_URL` 两套连接串的职责，移除代码内的默认凭据。
- 补齐 v2 检索集合（`fund_research_v2` / `finance_compliance_v2`）的构建与入库流程，使 `documents/` 的入库脚本与 `search/` 的在线预设对齐。
- 建立 Agent 评测体系：固定问题集、期望输出与期望工具轨迹、Trace / Observation 级评分、按模型与提示词版本的实验对比。当前 Langfuse 侧只有可观测性 Trace，尚无评分结果。
- 解耦 `rag_graph/grade_documents_node.py` 对 `test/graph2/` 下评分链的引用，使业务代码不依赖测试目录。
- 交易撮合目前为本地模拟；若未来接入真实通道，需要重新做安全验证、授权与审计设计。

---

## 免责声明

- 本项目仅用于**技术学习与交流**，用于理解多 Agent 系统的架构与工程化实践。
- 项目内容**不构成任何投资建议**，也不构成基金、证券或其他金融产品的推介。
- 不保证行情数据、检索结果、法规引用或模型输出的准确性、完整性与时效性；语料与行情均来自公开渠道，仅作工程验证。
- **不应直接用于真实资金交易**。账户、产品、订单与撮合均为模拟实现。
- 任何涉及真实交易的功能，都必须经过严格的安全验证、合规审查与明确授权后方可考虑；使用者需自行承担由此产生的全部风险与责任。

---
