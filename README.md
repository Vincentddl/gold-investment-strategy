# 黄金投资策略研究与纸面执行（v3.0-beta 冻结版）

> **v3.1-rc1 候选修订**：[完整复盘、基准复算和前向验收方案](docs/REVIEW_V31_RC1.md)。冻结信号不变。G8 收盘演示仅供研究，不能作为盘中下单指令。

> 本仓库收录黄金投资策略从知乎原文拆解、八轮实证回测与纠偏、参数冻结（v3.0-beta）到 CNY 隔离纸面执行（G7）的完整文档、可执行引擎与校验脚本。
> [完整项目归档与原始数据下载（Release）](https://github.com/Vincentddl/gold-investment-strategy/releases/tag/research-archive-20261207)

---

## 快速导航：你想看什么，直接点这里

| 你的目标 | 推荐直接阅读 | 说明 |
| :--- | :--- | :--- |
| **我是普通投资者 / 小白，想先看懂怎么用** | [小白投资指南与逻辑审计](docs/BEGINNER_GUIDE.md) | 通俗原理解读、真实 ETF 9 年对比、核心风险边界、5 步实操指南 |
| **我想看当前冻结策略的核心规则** | [最新版黄金投资策略](STRATEGY.md) | 默认模型 B（趋势+波动率）、黄金预算与仓位公式、CNY 执行门禁 |
| **我想看知乎原文纠偏后的底层理论** | [黄金投资周期理论（二十章定稿）](docs/THEORY.md) | 覆盖知乎原文公开部分的核心思想，并逐条标注纠偏与扩展 |
| **我想核对精确数学公式与费用计算** | [公式化执行规格与可复算示例](docs/EXECUTION_SPEC.md) | 从行情到信号、整数份额、佣金滑点、净值的逐式对照 |
| **我想查看 G1—G6 原始源码和测试** | [G1—G4 SQLite 账本](engine/G1_G4/) · [G5—G6 冻结信号与执行](engine/G5_G6/) | 两个原发行包分别涵盖交易记账核心和冻结策略集成，各附 SHA-256 清单 |
| **我想看策略成熟度与局限边界** | [八轮策略成熟度评估](docs/strategy-assessment.md) | 已验证边界、待前向检验事项与防过拟合声明 |
| **我想看实盘工程增强与月度影子对比** | [G8 工程优化与影子路线图](docs/OPTIMIZATION_ROADMAP.md) | 长假连续性修复、月度影子账户、闲置现金计息、高溢价买单拦截 |
| **我想看知乎原文 PDF 与 8 轮研究演进** | [研究档案索引](research/README.md) | 知乎原文 PDF + 53 轮完整研究记录（00—08 轮） |

---

## 仓库五层目录结构

```text
gold-investment-strategy/
├── README.md                  # 总导航首页
├── STRATEGY.md                # v3.0-beta 冻结策略总览
├── docs/                      # 【第 1 层：策略文档与理论】小白指南、二十章理论、公式规格、成熟度评估
├── engine/                    # 【第 2 层：可执行引擎与 G7 验收】SQLite 账本、冻结信号、行情门禁与纸面试运行
├── tools/                     # 【第 3 层：一键校验与复算工具】自动化测试、两周公式演示、证据恢复
├── research/                  # 【第 4 层：研究过程与原文】知乎原文 PDF 与 8 轮完整研究记录
└── archive/                   # 【第 5 层：早期历史归档源码】历轮源码（stage1—8、v2/v3-beta）与 SHA-256 溯源清单
```

| 顶层目录 | 职责 | 内部导航 |
| :--- | :--- | :--- |
| [`docs/`](docs/) | **策略说明与理论定稿** | `BEGINNER_GUIDE.md`、`THEORY.md`、`EXECUTION_SPEC.md`、`OPTIMIZATION_ROADMAP.md`、`strategy-assessment.md` |
| [`engine/`](engine/) | **可执行代码与 G7/G8 模块** | 见 [engine/README.md](engine/README.md)（含 `G1_G4`、`G5_G6`、`G7_validation`、`G7_6`~`G7_8`、`G8_enhanced`） |
| [`tools/`](tools/) | **一键测试与周度中文助手** | `run_checks.py`、`weekly_assistant.py`、`strategy_formula_demo.py`、`restore_artifacts.py` |
| [`research/`](research/) | **原文资料与八轮研究日志** | 见 [research/README.md](research/README.md)（`source/zhihu-original.pdf` + `history/00~08`） |
| [`archive/`](archive/) | **历轮原始归档代码与溯源** | 见 [archive/README.md](archive/README.md)（`legacy/` + `provenance.json`） |

---

## 本地运行与一键校验

```powershell
py -m pip install -r requirements.txt

# 1. 运行全部离线确定性单元测试与对账回归（118 项，含执行修订与盘中证据校验）
py tools/run_checks.py

# 2. 运行 G8 增强版 5 周完整中文演示（含春节休市、B vs B_MONTHLY、现金计息与高溢价拦截）
py tools/weekly_assistant.py --demo

# 3. 运行两周 CNY 合成行情公式复算示例（现金、份额、费用、净值）
py tools/strategy_formula_demo.py

# 4. 可选：从本地 8H 备份 ZIP 恢复验收证据后运行完整验收测试
py tools/restore_artifacts.py --backup "<本地备份 ZIP 路径>"
py tools/run_checks.py --with-artifacts
```

> `restore_artifacts.py` 会先核对外层 ZIP 的 SHA-256 和内部文件清单，只恢复验收所需的证据资料到 `engine/` 对应目录（已被 `.gitignore` 忽略），不会打开或修改真实前向数据库。若另行执行审计并需核对受保护库哈希，可通过环境变量 `GOLD_PROTECTED_DB` 指定路径。
