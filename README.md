# 🧠 SkillMind

**开源 Claude Code Skill 知识提炼系统**

将 GitHub 上的 `SKILL.md` 提炼为可复用的知识与方法，保存为 Obsidian 笔记或 Agent Skill。Skill 提取采用“来源台账 → 跨章节重组 → 双向语义审计”，保留原理、理由、步骤、示例教训、例外与依赖，避免逐章英译中、照抄和无依据扩写。

## 2.8.1：审计反例格式容错、合成缺处置兜底与调用开关台账约束（基于 2.8.0）

- **审计反例平铺容错与提示收紧**：`source_gaps` 条目若把 `source_span_ids`/`source_quote`/`output_quote`/`explanation` 平铺在顶层、未嵌套进 `counterexample` 对象（或嵌套对象为空），新增 `audit_evidence.counterexample_of` 会据此组装反例，再交由原 `valid_counterexample` 按同样标准校验（引用的 span、原文摘录、输出摘录、说明均须合法），因此有据的遗漏不再被误判为 `UNKNOWN`；审计提示词同时明确要求 `counterexample` 必须是每个条目内的嵌套对象。
- **合成缺处置兜底**：合成阶段经 2 次定点修复后，若剩余错误仅为「来源单元缺少处置」（`missing_disposition`），不再中止整篇提炼，而是把这些单元自动登记到 `uncovered` 并写明原因，草稿照常产出但 `extract_complete=false`，交由后续审计与人工复核；存在其他契约错误（未知 id、非法 uncovered、误排除、重叠等）时仍按原样失败。多批合并后的全局校验同样适用。原始模型响应仍按策略不落盘（`not_recorded_by_policy`），兜底信息只以单元 id 与原因的形式记录在草稿 `uncovered` 中。
- **调用开关台账约束**：台账提示词与台账修复提示词明确要求 frontmatter 中的操作性调用开关（如 `disable-model-invocation`、`user-invocable`）必须作为来源单元保留，含此类开关的 span 不得归入 `ignored_spans`。台账模板变化会改变 `template_hash`，旧提炼缓存自动失效。

## 2.8.0：超长 SKILL 分批合成、length 即时折半与全局 meta 汇总（基于 2.7.1）

- **按章节边界分批合成**：新增配置 `llm.synthesis_batch_units`（保守初值 `60`），当单份技能台账要点数超过阈值时，按原文 section 边界将 `units` 切批，每批仅传入本批 `units` 与关联 `relevant_source_spans`，并显式禁止将非本批要点记入 `uncovered`；所有批次由 Python 确定性合并并重排 `s0001..` / `k0001..` 后再做全量台账闭合校验。
- **`finish_reason: length` 透出与即时折半**：错误信息直接携带 `finish_reason`；遇到 `length` 截断不再用同一输入盲目重试，直接将当前批次 `units` 折半递归合成，折至单要点仍截断时明确失败终止（防无限递归）。
- **局部修复与全局 `meta` 汇总**：分批模式下每批先就地校验与局部修复；多批合并后补一次极短的 `synthesis-meta` 汇总调用，基于全部章节标题与各批局部 `meta` 生成整篇统一的 `name`、`intent` 与 `trigger_keywords`。

## 2.7.1：台账形状容错、纯身份去冗与合成期误排除拦截（基于 2.7.0）

- **台账形状容错**：当单批台账 `units` 已合法覆盖本批全部 `span_ids` 而仅省略 `ignored_spans` 键时，自动按 `ignored_spans: []` 处理（零多余调用）；若仍缺 span 或形状异常（`invalid_inventory_shape`），纳入 `inventory-repair` 最多 1 次定点修复。
- **纯来源身份去冗**：`_INVENTORY_TASK` 明确不单独为 frontmatter 中的纯技能名/slug（`name:`）建立无处安放的纯身份 unit，避免落入 `uncovered` 触发 `extract_complete=false`。
- **合成期误排除拦截**：合成阶段自动拦截将 `kind: purpose` 或含 `description:` / `Use when...` / 适用场景 / 触发条件的单元登记为 `excluded(attribution)`，经 `synthesis-repair` 定点改回正文 `source_ids`（不放松审计门）。

- **提示消歧与生成约束**：消解 `_SYNTHESIS_TASK` 中「删除空洞介绍」与「purpose 单元须进入台账闭合」的指令冲突；`_call_json()` 默认启用 `response_format={"type": "json_object"}` 并在遇到不支持该参数的 provider 时自动降级回退（亦可通过 `llm.json_mode: false` 关闭）。
- **双向定点修复与瘦身**：`synthesis-repair`（上限 2 次）改为仅回灌 `previous_synthesis`、`missing_units`、`valid_unit_ids` 与缺失单元关联的 `relevant_source_spans`，避免长文档修复输入膨胀；`_inventory()` 对称新增最多 1 次 `stage='inventory-repair'` 定点修复，覆盖漏 `span_id`、重复归属与未知 `span_id` 引用。
- **结构化字段诊断与模型漂移提示**：在不改变 `extraction_trace_v1` 封闭 schema 的前提下，为 `uncovered`、`excluded`、`meta` 与 `inventory` 校验失败补齐精确到路径与键名的结构化 `validation_errors`（不记录原文正文）；新增 `detect_model_drift()`，当返回模型与请求模型实质不一致时在控制台给出显式提示。

- 新 Skill 使用封闭结构 `semantic_distillation_v2`、`extract_v14` 与 `semantic_audit_v5`。旧 `semantic_distillation_v1` 产物仍按原契约审计和渲染；其他来源类型仍使用 `extract_v11`。版本标记协议变化，不是质量阈值。
- 最终正文可重新组织标题、合并跨章节的知识，不要求每个原章节都变成一段解释，也不强迫概念知识变成执行规则。必要命令、参数、数值保真，正文不反复附原文引句。
- 来源片段、内容要点、正文与来源的映射单独保存；未覆盖项必须声明。映射只证明关联存在，不代替语义支持核验。
- 用途描述原方法的目的与范围；通用读者措辞本身不等于新增能力，真实新增用途、前提或受众限制变化仍需阻断。原始技能名称可保留在来源证据或元信息中，无须另写一条名称知识；调用开关等行为信息仍须核验。
- 独立条件、否定、例外和封闭术语列表逐项保留，合并后仍明确各项限制的对象。不能用关联到整个台账单元代替内容完整。
- `audit` 分别检查台账是否漏掉原文、原文内容是否覆盖、产物主张是否有来源支持、正文是否真正重组提炼。Skill 不再凭某个覆盖率百分数放行；模型未完成、证据失效或不确定时返回 `UNKNOWN`，明确缺失/杜撰/仅复述则 `FAIL`。
- 完整、有效且参数一致的结果才能复用缓存。模型、生成参数、prompt/schema 变化会使旧结果失效；`extract --all` 强制重新请求。不完整结果不会自动批准。

负面语义判断必须提供 `counterexample` 对象，字段固定为 `source_span_ids`、`source_quote`、`output_quote`、`explanation`：引用实际来源片段，以原文和对应产物的真实摘录说明差异。只有缺失覆盖及台账遗漏可使用空的产物摘录。无效或缺少反例的判断为 `UNKNOWN`；另一项有据的 `FAIL` 仍优先阻断。摘录真实性校验分别在各自语言内进行，不要求中英文逐字对应，也不替代模型对含义的判断。

发布的 Markdown 旁有同名 `.evidence.json`，记录规范数据与实际文件 SHA256；两种格式都保留该证据。审计直接读取 JSON，不从 Markdown 反引号中猜原文。编辑 Markdown 后旧证据不再匹配，需要从审阅后的规范草稿重新发布；旧 Skill 笔记没有当前证据时审计为 `UNKNOWN`。

v2 的来源单元必须恰好进入正文引用、`excluded` 或 `uncovered`。`excluded` 目前仅支持 `reason_code: attribution`，绑定实际来源单元、片段、原文摘录和理由；纯致谢留在证据层，不进入正文、标题、用途或触发词。真实操作依赖、调用限制、目的和示例要点不能以元数据标签排除。实际蒸馏来源脚注仍保留。

排除候选结构完整后可以暂存审计，仍需逐项核验排除是否合理、产物是否混入致谢。这些核验合入现有 `source_inventory_status`，所有维度完整 PASS 才允许下游入库。真实 `uncovered` 非空仍表示不完整；未核准的排除令展示覆盖率为未测，不会抬高百分数。旧稿的 `uncovered` 不会被自动改成排除或 PASS。

台账阶段就将用途、调用开关、方法依赖与纯致谢拆成独立来源单元；同一原文片段可支持多个单元。纯致谢不能直接忽略。综合阶段使用固定单元及 id，不以局部摘录冒充整单元排除；遗留混合单元保留其方法内容及引用，不能用用途已在其他单元或 meta 出现为由批准排除。

v2 审计的每项排除判断必须声明 `scope: whole_unit`，并将完整单元归为 `attribution_only`、`mixed`、`method` 或 `unknown`。只有整单元为纯署名且独立判断 `justified` 才能批准；`kind` 标签不是准入白名单。共享函数 `validate_exclusion_approval` 只核验这份证据协议，不重新做语义判断。旧 v2 审批缺少该证据时不能用于新的下游写入，需要重新核验；历史原始结论保留。

Skill 提取诊断采用 `extraction_trace_v1`：运行、来源、调用和尝试身份关联实际阶段、脱敏错误及 cause、`finish_reason`、usage 和带具体单元/片段 ID 的校验详情。每次尝试保存独立事件，当前失败缓存保存同一安全诊断及 artifact 相对引用/SHA256。默认目录为配置数据 home 内的 `cache/diagnostics`，可通过 `diagnostics_dir` 指定；无需保留 provider 响应正文、鉴权头或原始 traceback，未取得的信息为 null 并说明原因。日志事件不随提取缓存清理删除，历史保留由本机维护。

提取的默认资源预算继承 main 原实现：每批 12000 字符、请求超时 120 秒、最多 2 次重试、输出上限 16384 token、温度 0.2；审计继承 180 秒与 32768 输出 token。它们是请求预算，不是内容质量阈值，可通过 `llm` / `llm_profiles.extract` / `llm_profiles.audit` 中的 `batch_chars_per_request`、`timeout`、`max_retries`、`max_tokens`、`temperature` 调整。推理 token 可能占用输出预算，截断不会被修补成完整成功。展示覆盖率的 weak 权重 0.5 继承旧审计公式，仅作信息展示。

---

## ✨ 核心特性

- 📥 **采集**：从本地目录或 Git 仓库采集 `SKILL.md`，SHA256 哈希去重
- 🔬 **提取**：LLM 动态 Schema 提取（命令型/概念型/决策型），支持请求级缓存
- 📋 **审核**：草稿管理 → 人工编辑 → 发布，确保知识质量
- 📄 **渲染**：生成完全兼容 Obsidian Dataview 的 Markdown 笔记
- 🔍 **搜索**：可选集成 Chroma 向量库，支持语义搜索
- 🔄 **同步**：监听 Vault 变更，增量更新索引

---

## 🚀 快速开始

### 安装

```bash
pip install -e .
# 可选：启用语义搜索
pip install -e ".[search]"
```

### 配置 LLM

```bash
# 设置 API Key（以 OpenAI 为例）
export OPENAI_API_KEY="sk-..."

# 配置模型（默认：openai/gpt-4o-mini）
skillmind config --model openai/gpt-4o-mini

# 配置 Obsidian Vault 路径
skillmind config --vault ~/Documents/ObsidianVault
```

支持所有 litellm 兼容模型，例如：
- `openai/gpt-4o-mini`
- `anthropic/claude-3-haiku-20240307`
- `ollama/llama3`（本地模型）

---

## 📖 使用流程

### 1. 采集 Skill 文件

```bash
# 从 Git 仓库采集
skillmind ingest skill https://github.com/anthropics/claude-code-skills

# 从本地目录采集
skillmind ingest skill ~/my-skills-collection
```

### 2. 提取知识

```bash
# 提取所有缓存文件
skillmind extract

# 提取指定文件（前缀匹配）
skillmind extract --skill pg-upgrade

# 提取后自动批准
skillmind extract --auto-approve
```

### 3. 审核草稿

```bash
# 查看所有待审核草稿
skillmind review

# 编辑某个草稿
skillmind edit skill-8f3a1b2
```

### 4. 发布到 Obsidian

```bash
# 发布单个（默认写入 Obsidian Vault）
skillmind publish skill-8f3a1b2

# 批量发布全部
skillmind publish --all

# 可选：同时或只发布为 Agent Skill（<dir>/<name>/SKILL.md）
skillmind config --skill-dir ~/agent-skills
skillmind publish skill-8f3a1b2 --format skill
skillmind publish skill-8f3a1b2 --format both --skill-dir ~/agent-skills
```

### 5. 语义搜索（需安装 chromadb）

```bash
# 重建索引
skillmind sync

# 搜索
skillmind search "零停机升级数据库"
skillmind search "kubernetes 滚动部署" --top-k 10
```

### 6. 状态与更新检查

```bash
# 查看统计
skillmind status

# 检查上游仓库是否有更新
skillmind update --check
```

---

## 🗂️ 目录结构

```
~/.skillmind/
├── config.yaml          # 配置文件
├── hashes.yaml          # 已采集文件的 SHA256 记录
├── cache/
│   ├── repos/           # 克隆的 Git 仓库
│   ├── raw/             # 原始 SKILL.md 缓存
│   └── extract_cache/   # LLM 提取结果缓存（避免重复调用）
├── drafts/              # 待审核草稿（JSON）
├── vault/
│   ├── _drafts/         # Vault 内草稿区
│   └── skills/          # 已发布的 Markdown 技能卡片
└── chroma/              # 向量索引（可选）
```

---

## 📝 生成的 Obsidian 笔记格式

```markdown
---
uuid: skill-8f3a1b2
name: 零停机 PostgreSQL 大版本升级
type: ["command-oriented","decision-tree"]
tags: [postgresql, migration, zero-downtime]
status: published
draft: false
---

# 零停机 PostgreSQL 大版本升级

## 📌 一句话总结
...

## ⚠️ 难点注意
...

## 🧩 执行流程
...
```

完全兼容 Dataview 查询：

```dataview
LIST FROM #migration WHERE draft = false SORT created DESC
```

---

## ⚙️ 技术栈

| 组件 | 库 |
|------|-----|
| CLI 框架 | Typer + Rich |
| LLM 集成 | litellm |
| Markdown 解析 | 内置正则 + mistune |
| Git 操作 | GitPython |
| 向量搜索 | Chroma（可选） |
| 文件监听 | watchdog（可选） |

---

## 📜 许可证

MIT License
