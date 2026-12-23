# Kettle Ops MCP

服务入口为 `kettle-ops-mcp`。默认 stdio，由客户端按需启动，提供 21 个只读工具。MCP 和 CLI 使用同一套项目配置、[图存储适配器](graph-adapters.md)和查询逻辑。

## 接入双容器部署

按 [双容器部署手册](docker.md) 启动服务后，在客户端选择 Streamable HTTP，地址为 `http://127.0.0.1:8765/mcp`。Codex 注册命令为 `codex mcp add kettle-ops --url http://127.0.0.1:8765/mcp`。维护时执行 `docker compose exec -T mcp kettle-ops update --project sample_retail`。

## 用 Codex 启动本地 stdio 服务

在仓库根目录执行。首次部署请先按 [安装说明](../README.md) 启动 Neo4j、创建约束，并按 [样本说明](../samples/README.md) 扫描样本。

```bash
uv sync --locked
codex mcp add kettle-ops -- "$PWD/.venv/bin/kettle-ops-mcp" --config "$PWD/samples/projects.yaml"
```

新会话中可以问「用 kettle-ops 查看 sample_retail 的 SHOP.ORDERS 会影响哪些下游表和任务，并列出证据」。预期影响 4 张下游表、2 个 Job 和 1 个转换。

其他支持 stdio 的客户端也可使用下面的配置，将两处绝对路径替换为本机路径。

```json
{
  "mcpServers": {
    "kettle-ops": {
      "command": "/path/to/kettle-ops/.venv/bin/kettle-ops-mcp",
      "args": ["--config", "/path/to/kettle-ops/samples/projects.yaml"]
    }
  }
}
```

接入实际项目时，将配置路径换为本机的 `config/application.yaml`。服务按 `--config`、环境变量 `KETTLE_CONFIG`、仓库默认配置的顺序选取 YAML。Neo4j 密码沿用服务端环境变量或仓库的 .env，客户端只需配置启动命令和路径。

## 本机 Streamable HTTP

```bash
uv run --locked kettle-ops-mcp --transport streamable-http --port 8765 --config samples/projects.yaml
```

保持终端运行，客户端连接 `http://127.0.0.1:8765/mcp`。服务仅监听本机回环地址，提供只读工具，本机进程可以访问配置中列出的项目。若客户端启用了 SOCKS 代理，请让本地地址直连。按 Ctrl+C 停止服务。

## 工具调用

先调用 `kettle_projects` 获取项目名，再调用 `kettle_status` 核对环境和扫描时间。除项目列表、环境检查和图谱初始化外，每次调用都需要 `project`。例如，调用 `kettle_impact` 时传入以下参数。

```json
{"project":"sample_retail","table":"SHOP.ORDERS","depth":5,"limit":50}
```

| 工具 | 主要参数 |
|---|---|
| kettle_projects、kettle_doctor | 无必填项 |
| kettle_status、kettle_errors、kettle_unresolved | project |
| kettle_search | project、keyword |
| kettle_flow、kettle_callers、kettle_dependencies、kettle_references | project、file |
| kettle_columns | project、table（表名或表 UID） |
| kettle_column_issues、kettle_logs | project |
| kettle_diagnose | project、log（kettle_logs 返回的文件名） |
| kettle_usage、kettle_upstream、kettle_downstream、kettle_impact | project、table（表或字段的全名或 UID） |
| kettle_variable、kettle_connection | project、name |
| kettle_inspect | project，可选 check，取 all、orphans、cycles、multiple-writers 或 broken-references |

例如向 `kettle_upstream` 传入 `{"project":"sample_retail","table":"MART.CITY_DAILY.REVENUE"}`，可以追到 `SHOP.PAYMENTS.AMOUNT`。结果缺失时查 `kettle_column_issues`。调用 `kettle_diagnose` 时传入 `{"project":"sample_retail","log":"nightly-demo.log"}`。日志诊断的限制见 [故障排查](troubleshooting.md)。

列表查询可传 `limit`（1 至 500），递归查询可传 `depth`（受 analysis.max_depth 限制）。重名时用相对路径或搜索结果的 UID。工具同时返回 structuredContent 和 JSON 文本。先检查 isError，再看 warnings、truncated 和 results。解析异常、过期证据与推导关系的含义见 [图谱约定](graph-schema.md)。

## 图谱维护

需要通过 MCP 维护图谱时，在 stdio 客户端启动参数中加入 `--allow-write`，重启客户端连接。此时额外提供 `kettle_init`、`kettle_scan` 和 `kettle_update`。后两者要求明确指定项目，更新时会清理已删除文件对应的图谱数据。检查返回的 failed、stale 和 issues 判断是否有解析异常。源项目的 SQL、Shell 和 Kettle 任务仅用于静态解析。
