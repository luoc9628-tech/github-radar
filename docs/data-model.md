# SQLite数据模型与核验

数据库默认 `data/radar.sqlite3`，架构版本 `PRAGMA user_version=1`。

| 表 | 唯一键 | 用途 |
|---|---|---|
| repositories | GitHub数字repository id | 稳定身份、最新仓库元数据、来源、发现通道与观察名单标记。重命名不创建新身份。 |
| star_snapshots | repo_id + UTC day | 每日最后观测的Star/Fork，用于D−7/D−30准确日期净增。 |
| observations | repo_id + observed_at | 追加保留的每次元数据观测，避免同日刷新使历史报告失去核验依据。 |
| details | repo_id + kind | README/LICENSE正文、文件SHA、活动覆盖时间与完整性。 |
| activity | repo_id + kind + item_id | SHA去重的提交、ID去重的Issue/PR与Release。 |
| api_cache | URL | 脱敏JSON、ETag、Link、检查时间；不保存Authorization或请求凭据。 |
| runs | 自增ID | 运行起止、ok/partial/failed状态、请求数、错误和搜索条件。 |
| reports | 报告相对路径 | 内容SHA256、生成时间与指标清单，便于检测人工改动。 |
| recommendations | kind + repo_id + path | 日/周独立推荐历史与变化指纹。 |

`repositories.metadata` 是白名单字段，不保存完整owner/permissions等对象。`star_snapshots.source` 区分索引搜索与直接仓库API；条件请求304视为已向服务器重新验证，可形成新一天观测；纯TTL缓存不产生新的采集时间。

用系统自带Python检查数据，无需安装sqlite命令行工具：

```bash
python3 - <<'PY'
import sqlite3
db = sqlite3.connect('data/radar.sqlite3')
print(db.execute('PRAGMA integrity_check').fetchone())
for row in db.execute('''SELECT r.id,r.full_name,s.day,s.stars,s.observed_at
                        FROM repositories r JOIN star_snapshots s ON r.id=s.repo_id
                        ORDER BY s.stars DESC LIMIT 10'''):
    print(row)
PY
python3 -m radar verify
```

`verify` 核对文件哈希、可见Star/Fork/增长/总分、观测记录、权重范围及SQLite完整性，并在原始缓存仍可用时核对源Star/Fork。`source_cache_unavailable`表示该历史响应已被后续采集替换或未保留，不伪装成已比对来源。它不联网，也不能替代对GitHub源内容或商业分析的独立复核。首次验收额外将所有当日快照与原始API缓存逐项交叉验证，结果见验收记录。

MVP没有自动迁移框架。升级前备份数据库；未来更改架构应增加user_version与显式迁移。不要把单元测试的合成历史导入真实数据库。
