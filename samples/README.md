# Kettle 静态分析样本

这些合成项目用于测试 KJB、KTR、SQL、Shell 和配置的静态解析。连接使用虚构主机名，未提供业务数据库或运行凭据。请用 kettle-ops 扫描，勿直接执行目录内的 Shell、Job 或 SQL。故障集中刻意保留了损坏文件和循环调用。

## 本地实测

| 项目 | 方言 | 登记文件 | 节点 | 关系 | 字段 | 字段血缘关系 | 字段缺口 | 解析异常或不确定项 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| [sample_retail](retail/jobs/nightly.kjb) | PostgreSQL | 8 | 81 | 193 | 26 | 14 | 0 | 0 |
| [sample_crm](crm/sync.kjb) | MySQL | 5 | 47 | 101 | 15 | 8 | 0 | 0 |
| [sample_faults](faults/loop_a.kjb) | Oracle | 8 | 36 | 67 | 6 | 5 | 1 | 11 |

共 22 个源文件，其中 [retired.sql](retail/backup/retired.sql) 用于验证排除规则。全量扫描登记 21 个文件。紧接着运行 update 时，19 个未变文件跳过，2 个损坏文件重试，节点和关系总数保持不变。

## 复现

首次部署按 [项目说明](../README.md) 完成 init。以下命令从仓库根目录执行，使用独立的 [样本配置](projects.yaml)，保留原有 erp 配置。已有样本图谱时可直接查询。

```bash
for project in sample_retail sample_crm sample_faults; do
  uv run --locked kettle-ops scan --config samples/projects.yaml --project "$project"
done
```

### 零售结算

```bash
uv run kettle-ops impact SHOP.ORDERS --config samples/projects.yaml --project sample_retail
uv run kettle-ops upstream MART.CITY_DAILY.REVENUE --config samples/projects.yaml --project sample_retail
uv run kettle-ops diagnose nightly-demo.log --config samples/projects.yaml --project sample_retail
uv run kettle-ops downstream SHOP.REFUNDS --config samples/projects.yaml --project sample_retail
```

[采集转换](retail/trans/load.ktr) 将订单数据分流到核对表 OPS.PAYMENT_CHECK 和暂存表 STG_CN.ORDERS。后者经 [销售明细](retail/sql/fact.sql) 写入 DW.FACT_SALES，再进入 [门店日报](retail/sql/daily.sql) 的 MART.CITY_DAILY。预期影响 4 张下游表、2 个 Job 和 1 个转换。退款只应流向 STG_CN.REFUNDS 和 OPS.REFUND_COUNT。KJB 的失败分支使用内嵌 SQL，编辑器中残留的旧文件路径应被忽略。

日报收入经由销售明细和暂存订单回溯到 SHOP.PAYMENTS.AMOUNT。[模拟失败日志](retail/logs/nightly-demo.log) 独立于扫描清单，用于验证写订单时的重复键错误定位。

### 跨库同名表

```bash
uv run kettle-ops upstream MART.MEMBER_SUMMARY --config samples/projects.yaml --project sample_crm
uv run kettle-ops callers east/customer.ktr --config samples/projects.yaml --project sample_crm
```

东区和西区都使用 customer.ktr 和 CORE.CUSTOMER。用相对路径区分转换，表用查询结果中的 UID 区分。两个来源先各自进入暂存表，再由 [rollup.sql](crm/rollup.sql) 汇总。

### 故障巡检

```bash
uv run kettle-ops inspect all --config samples/projects.yaml --project sample_faults
```

预期返回 16 条记录。11 条解析问题包含损坏的 [SQL](faults/invalid.sql) 和 [KTR](faults/malformed.ktr)、失效路径、动态引用、未定义变量、未知连接、未支持插件和断开的步骤。其余 5 条为两个疑似孤立文件、同一调用环的两个入口、两个文件共同写入 ODS.ACCOUNT_STATE 的一条告警。孤立候选仍需核查外部调度。

## 自动化验证

[样本回归测试](../tests/test_samples.py) 在临时副本里修改配置、损坏和修复 SQL、删除一个同名转换，再对比血缘。额外生成 10 条独立链路、共 100 个 SQL 文件，修改其中一个，验证只重解析该文件，另 99 个文件跳过。

```bash
uv run --locked pytest -q tests/test_samples.py
KETTLE_TEST_NEO4J=1 uv run --locked pytest -q
```

第二条命令运行全套测试，包括本地 Neo4j 读写。测试使用随机项目名并清理临时图谱，保留上述三个演示项目。测试范围不包含 Pentaho 引擎运行和业务数据库执行。
