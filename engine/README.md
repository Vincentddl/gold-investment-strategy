# 可执行引擎与 G7 纸面验收（`engine/`）

本目录集中存放策略的核心记账引擎、冻结信号集成、历史对账回放以及 CNY 纸面试运行代码。

| 子目录 | 模块定位 | 核心文件 |
| :--- | :--- | :--- |
| [`G1_G4/`](G1_G4/) | 原 SQLite 核心账本、不可篡改订单/成交与回滚回归测试 | `original/core.py`、`original/test_core.py` |
| [`G5_G6/`](G5_G6/) | 原 G56 冻结信号计算、周度调度、结算与周报 | `original/integration.py`、`original/pipeline.py` |
| [`G7_validation/`](G7_validation/) | G56 Hotfix、CDE 引擎、GLOBAL E1 / CNY E5 / F 对账与 SQLite 回放 | `inputs/Gold_Stage8G_Hotfix/`、`accept_original.py`、`run_validation.py` |
| [`G7_6/`](G7_6/) | 518880 备用盘后行情源与异常跳价拦截 | `quote_shadow.py`、`audit_g76.py` |
| [`G7_7/`](G7_7/) | 上金所 / 上交所官方交易日历与盘后收盘证据门禁 | `availability.py`、`calendar_audit.py`、`audit_g77.py` |
| [`G7_8/`](G7_8/) | CNY 隔离纸面观察流程与合成演练 | `cny_pilot.py`、`first_week.py`、`rehearse_g78.py` |
| [`G8_enhanced/`](G8_enhanced/) | 工程执行增强与月度影子对比（长假跨周连续性、现金计息、高溢价买单拦截、`CNY_B_MONTHLY`） | `enhanced_engine.py`、`test_enhanced.py` |

在仓库根目录执行 `py tools/run_checks.py` 可一键运行离线单元测试。
