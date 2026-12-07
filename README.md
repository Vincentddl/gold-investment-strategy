# 黄金策略研究与纸面执行

这是第八轮 8H 的本地 Git 归档草案。冻结参数、原研究源码、隔离回放和数据证据校验保留各自版本。策略判断和证据边界见 [八轮策略成熟度](docs/strategy-assessment.md)。

| 目录 | 用途 |
|---|---|
| `legacy/` | 经 ZIP 完整性校验后提取的历轮策略、回测源码和说明 |
| `G7_validation/` | G56 核心、CDE 引擎、E1/E5/F 对账和 SQLite 回放 |
| `G7_6/`、`G7_7/` | 备用行情、官方日历和可用性门禁 |
| `G7_8/` | CNY 隔离纸面观察流程和合成演练 |
| `provenance.json` | 源 ZIP 的 SHA-256 与收录成员清单 |

原始行情、账本、运行时状态、完整聊天记录及归档 ZIP 保存于已核验的 8H 本地备份。调试数据可从备份恢复到 Git 忽略的目录。原始策略参数保留，便携副本的宿主路径由配置提供。

```powershell
py -m pip install -r requirements.txt
py tools/run_checks.py
py tools/restore_artifacts.py --backup "D:\Gold_Strategy_Backup\Gold_Strategy_8H_Local_Backup_20261207_180232.zip"
py tools/run_checks.py --with-artifacts
```

`restore_artifacts.py` 核对外层 ZIP 的 SHA-256 和内部文件清单，只恢复验收所需的资料。校验运行不会打开实际前向库。若另行执行审计且需要核对受保护库的哈希，可通过环境变量 `GOLD_PROTECTED_DB` 指定该库。历轮研究的原脚本保留当时的输入路径习惯，完整复现需参照各轮原包。
