# 黄金策略研究与纸面执行

**先看 [最新版黄金投资策略](STRATEGY.md)**，其中汇总了 v3.0-beta 的信号、黄金预算内的仓位规则、CNY 执行门禁和验证进度。

如果你是初次接触本策略的普通投资者，建议先阅读 **[面向小白的完整逻辑审计与投资指南](docs/BEGINNER_GUIDE.md)**（含通俗原理解读、真实 ETF 历史表现对比、核心风险边界与 5 步落地指南）。

[公式化执行规格与可复算示例](docs/EXECUTION_SPEC.md)覆盖从行情到信号、目标仓位、整数份额、费用、现金和最终净值的整条路径。

[研究过程与知乎原文分析](research/README.md)按轮次收录早期对话记录、研究假设、回测结论和参数冻结过程。[完整项目归档](https://github.com/Vincentddl/gold-investment-strategy/releases/tag/research-archive-20261207)提供原始数据、结果包、SQLite 账本和验收证据。

本仓库归档第八轮的冻结参数、原研究源码、隔离回放和数据证据校验。策略判断和证据边界见 [八轮策略成熟度](docs/strategy-assessment.md)。

| 目录 | 用途 |
|---|---|
| `legacy/` | 经 ZIP 完整性校验后提取的历轮策略、回测源码和说明 |
| [`G1_G4/`](G1_G4/) | 原 SQLite 核心、订单与成交、回滚及回归测试 |
| [`G5_G6/`](G5_G6/) | 原 G56 冻结信号、周度调度、结算和周报 |
| `G7_validation/` | G56 Hotfix、CDE 引擎、E1/E5/F 对账和 SQLite 回放 |
| `G7_6/`、`G7_7/` | 备用行情、官方日历和可用性门禁 |
| `G7_8/` | CNY 隔离纸面观察流程和合成演练 |
| `provenance.json` | 源 ZIP 的 SHA-256 与收录成员清单 |

原始行情、账本、运行时状态、完整聊天记录及归档 ZIP 保存在完整项目归档的附件里，同时有本地备份。调试资料可恢复到 Git 忽略的目录。运行时请核对数据库路径及版本。

```powershell
py -m pip install -r requirements.txt
py tools/run_checks.py
py tools/restore_artifacts.py --backup "<本地备份 ZIP 路径>"
py tools/run_checks.py --with-artifacts
```

`restore_artifacts.py` 核对外层 ZIP 的 SHA-256 和内部文件清单，只恢复验收所需的资料。校验运行不会打开实际前向库。若另行执行审计且需要核对受保护库的哈希，可通过环境变量 `GOLD_PROTECTED_DB` 指定该库。历轮研究的原脚本保留当时的输入路径习惯，完整复现需参照各轮原包。
