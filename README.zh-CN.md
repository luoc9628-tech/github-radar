# GitHub-Radar

[English](README.md) · [日报节选](examples/daily.md) · [周报节选](examples/weekly.md) · [测试](https://github.com/luoc9628-tech/github-radar/actions/workflows/tests.yml)

用 SQLite 保存公开 GitHub 仓库的每日观测，从有日期的真实快照计算 Star 净增。六条搜索通道抽样发现近一年创建的项目，观察名单补充成熟项目。工具按 GitHub 数字 ID 跟踪已知仓库，生成带原始来源和证据覆盖范围的简体中文日报、周报。

![核验历史快照和报告指标的真实终端输出](docs/verify.png)

2026 年 11 月 11 日的采集记录了 59 个仓库。日报收录 10 项，周报收录 5 项。截图展示在历史副本上复核的结果。公开节选保留其中一个组织仓库的观测值和评分。

## 安装与运行

需要 macOS 或 Linux、Python 3.9 及以上版本和系统时区数据。运行时只使用 Python 标准库。

```sh
git clone https://github.com/luoc9628-tech/github-radar.git
cd github-radar
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
github-radar status
github-radar run --candidate-limit 6 --detail-limit 2 --activity-pages 1 --max-requests 25
github-radar report --kind weekly
github-radar verify
```

源码目录也支持直接运行 `python3 -m radar`。报告保存在 `reports/daily/` 和 `reports/weekly/`。安装版默认使用当前目录，可通过 `github-radar --root 路径 status` 指定工作区。

## 配置与自动化

编辑 [config/radar.json](config/radar.json)。例如将 `watchlist` 改为 `["python/cpython"]`，运行 `collect --no-discovery` 只刷新观察名单和已有仓库。使用独立工作区时，可把默认配置复制到其 `config/radar.json`。

匿名访问受 GitHub 限额约束。认证采集读取环境变量 `GITHUB_TOKEN` 或 `GH_TOKEN`，请使用仅可读取公开仓库的凭据。首次采集后，可通过自己的调度器每天执行 `scheduled`，北京时间周日额外生成周报。[调度说明](docs/scheduling.md) · [凭据与安全](SECURITY.md)

## 如何读报告

- 7 天和 30 天净增要求对应 UTC 日期有快照，缺失时显示“数据不足”。保留负增长。
- 采集器区分 Issue 和 PR。分页截断时，报告给出已观察到的数量下界。证据不足时会少于目标条数。
- 退出码 2 表示采集部分完成。`run` 可用已采集证据生成报告，`scheduled` 此时保留旧报告。
- 商业价值和研究计划来自规则分析。构建、客户数和收入需要另行验证。评分无需 OpenAI API Key。

## 架构

GitHub REST API → 采集器 → SQLite → 证据提取与评分 → Markdown → 文件与指标核验。数据库、备份、日志和原始报告留在工作区。[架构图](README.md#architecture) · [评分规则](docs/scoring.md) · [数据模型](docs/data-model.md) · [贡献指南](CONTRIBUTING.md) · [MIT 许可](LICENSE)
