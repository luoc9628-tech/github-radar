import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .analysis import WEIGHTS, analyze_repo, substantive_change
from .util import dumps, parse_time, stamp, text, utcnow


def growth_line(item, days):
    g = item["growth"][str(days)]
    if g["delta"] is None:
        return "- %s天增长：数据不足（缺少 %s 的真实快照）" % (days, g["baseline_day"])
    return "- %s天增长：%+d Star（基线 %s，%s Star；观测 %s）" % (days, g["delta"], g["baseline_day"], format(g["baseline_stars"], ","), g["baseline_observed_at"])


def count_label(item, kind, value):
    detail = item["details"].get(kind)
    if not detail or detail["missing"]:
        return "未知"
    prefix = "" if detail["complete"] and kind not in item["stale"] else "至少 "
    return prefix + str(value)


def render_item(item, number, kind):
    p, sources = item["profile"], item["sources"]
    lines = ["## %d. %s" % (number, text(item["name"])),
        "<!-- radar-id:%s -->" % item["id"], "",
        "- GitHub：[%s](%s)" % (text(item["name"]), item["url"]),
        "- 唯一标识：GitHub repository id `%s`；范围：%s" % (item["id"], "成熟观察名单" if item["mature"] else "近12个月新项目"),
        "- 创建日期：%s；观测时间（UTC）：%s" % (item["created_at"], item["observed_at"]),
        "- 当前 Star：**%s**；Fork：%s" % (format(item["stars"], ","), format(item["forks"], ",")),
        growth_line(item, 7), growth_line(item, 30),
        "- 技术栈：主要语言 **%s**（GitHub 元数据）；完整依赖与架构尚未静态审计" % text(item["language"]),
        "- 核心功能（仓库原文）：%s" % text(item["description"], 700),
        "- 问题与使用价值（分析）：%s；%s。" % (p["problem"], p["value"]),
        "- 开发活跃度：近30天默认分支提交 %s；有更新的 Issue %s、PR %s（去重，不含相互重复计数）；已发布 Release %s。" % (
            count_label(item, "commits", item["counts"]["commits"]), count_label(item, "issues", item["counts"]["issues"]),
            count_label(item, "issues", item["counts"]["prs"]), count_label(item, "releases", item["counts"]["releases"])),
        "- 提交质量线索：已观测提交中 %s 个被消息规则识别为时间戳/文档/依赖更新或合并提交，评分不计这些提交；其余提交也未逐个验证代码差异。" % item["counts"]["noise_commits"],
        "- 二次开发建议（分析）：%s。%s。" % (p["extension"], p["difficulty"]),
        "- 商业价值（待验证假设）：%s；未验证收入、付费客户数或市场规模。" % p["business"],
        "- 许可证：**%s**。%s。" % (text(item["spdx"]), item["license_assessment"]),
        "- 竞争对照候选：%s；上述为同类/邻近替代方案，尚未逐项验证功能重叠与当前市场份额。" % "、".join("[%s](%s)" % pair for pair in p["competitors"]),
        "- 关键风险：%s；Star 不是用户量或收入，创建日期不代表技术首次出现。" % p["risk"],
        "- 综合评分：**%.1f/100**（启发式初筛，缺失项计0，不按已知权重放大）。" % item["score"],
        "- 评分明细：" + "；".join("%s %.1f/%s" % (name, item["scores"][name], cap) for name, cap in WEIGHTS.items()),
        "- 推荐依据：%s。" % item["change_reason"]]
    latest = item["latest_commit"]
    if latest:
        lines.append("- 默认分支最近提交：[%s](%s)，%s；原始提交说明：%s" % (latest["sha"][:10], latest["url"], latest["date"], text(latest["message"], 220)))
    else:
        lines.append("- 最近代码提交：未获取，不用 pushed_at 代替代码提交时间。")
    release = item["latest_release"]
    if release:
        lines.append("- 最近 Release：[%s](%s)，发布时间 %s%s。" % (text(release["tag_name"]), release["html_url"], release["published_at"], "（预发布）" if release.get("prerelease") else ""))
    else:
        detail = item["details"].get("releases")
        lines.append("- 最近 Release：%s。" % ("API 返回范围内未发现发布记录" if detail and not detail["missing"] else "未获取"))
    if item["readme_evidence"]:
        lines.append("- README 证据片段（原文，非独立验证）：")
        lines.extend("  > " + text(e, 300) + "\n" for e in item["readme_evidence"])
    if item["missing"] or item["stale"]:
        lines.append("- 证据缺口：缺失/不可访问 %s；超过48小时的证据 %s。" % ("、".join(item["missing"]) or "无", "、".join(item["stale"]) or "无"))
    lines.append("- 证据时间与覆盖：" + "；".join("%s=%s (%s)" % (k, v["fetched_at"] if v else "未获取", "完整响应" if v and v["complete"] and not v["missing"] else "缺失/截断") for k,v in item["details"].items()))
    lines.append("- 原始来源：" + "、".join("[%s](%s)" % (label, sources[key]) for label,key in (("仓库 API", "metadata_api"), ("README", "readme"), ("LICENSE", "license"), ("提交", "commits"), ("Issues", "issues"), ("PRs", "prs"), ("Releases", "releases"))))
    if kind == "weekly":
        lines.extend(["", "### 深度分析与验证计划", "",
            "1. **产品切入**：以 %s 的公开功能为起点，访谈3名目标用户，记录其现有替代工具、每周任务频次、错误成本和付费意愿。上述价值判断尚未得到客户验证。" % text(item["name"]),
            "2. **技术可行性**：%s。Codex 可辅助实现适配、测试与文档；仅凭主要语言和 README 无法确认构建成功率与工程质量。后续应在隔离环境、人工审查依赖后验证最小任务。" % p["difficulty"],
            "3. **两周二开实验**：第一周复现一个有验收指标的用户流程，定义成功率、耗时、资源费用与数据边界；第二周实现一个差异化功能并比较修改前后的指标。%s。" % p["extension"],
            "4. **竞争验证**：对照上述候选，用同一任务比较部署时间、扩展接口、数据导出和总成本。若项目只是上游封装、差异不足，降低优先级；创新性当前最高只给4/10。",
            "5. **商业与许可门槛**：%s。先核对 LICENSE 全文、依赖和模型权重，列明计划采用的托管/修改/分发方式。未确认许可前，不把闭源 SaaS 或再分发收入计入可行收益。" % item["license_assessment"],
            "6. **继续/停止条件**：至少3位试用者完成核心任务，测得成本与交付时间，取得明确付费意向，且商业许可路径可行后继续；核心功能不稳定、维护中断或许可不适用时停止投入。",
            "7. **尚未回答**：实际用户留存、收入、生产可靠性、漏洞、维护者集中度、依赖许可证和技术独创性均未独立核验。本报告的“深度”包含证据展开与研究计划，不代表已经完成源码/市场尽调。"])
    return "\n".join(lines)


def create_report(db, root, kind, config, now=None):
    now = now or utcnow()
    period = now.date().isoformat() if kind == "daily" else "%s-W%02d" % now.date().isocalendar()[:2]
    relative = "reports/%s/%s.md" % (kind, period)
    target_count = config[kind + "_count"]
    candidates, suppressed = [], 0
    for row in db.conn.execute("SELECT * FROM repositories").fetchall():
        if (now - parse_time(row["observed_at"])).total_seconds() > config["max_metadata_age_hours"] * 3600:
            continue
        item = analyze_repo(db, row, now)
        if not item["eligible"] or (item["mature"] and not item["watched"]):
            continue
        # Require enough primary material to support a software recommendation.
        if not item["details"]["readme"] or not item["readme_evidence"] or not item["latest_commit"]:
            continue
        previous = db.conn.execute("""SELECT rec.* FROM recommendations rec JOIN reports r ON rec.path=r.path
            WHERE rec.kind=? AND rec.repo_id=? AND rec.path!=?
            ORDER BY r.generated_at DESC LIMIT 1""", (kind, item["id"], relative)).fetchone()
        reasons = substantive_change(json.loads(previous["fingerprint"]), item["fingerprint"]) if previous else ["本类报告首次收录，有仓库与 README/提交证据支持初筛"]
        if not reasons:
            suppressed += 1
            continue
        item["change_reason"] = "；".join(reasons)
        candidates.append(item)
    # Mature projects cannot displace the required focus on recent repositories.
    new = sorted((i for i in candidates if not i["mature"]), key=lambda i: (-i["score"], -i["stars"], i["id"]))
    mature = sorted((i for i in candidates if i["mature"]), key=lambda i: (-i["score"], i["id"]))
    selected = new[:target_count]
    if len(selected) < target_count:
        selected.extend(mature[:min(config["mature_report_limit"], target_count - len(selected))])
    last_run = db.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    lines = ["# GitHub-Radar %s · %s" % ("每日情报" if kind == "daily" else "每周研究", period), "",
        "生成时间：%s（UTC）。本次收录 %s/%s 个项目，跳过 %s 个没有达到变化阈值的重复项目。" % (stamp(now), len(selected), target_count, suppressed), "",
        "事实来自 GitHub 官方 REST API；产品定位、二次开发、商业价值与创新性属于启发式分析，未验证收入。原文证据保留原语言，分析使用简体中文。",
        "",
        "- 近12个月使用日历日期窗口；少量成熟项目仅从观察名单进入。搜索为有预算的分层抽样，并非全 GitHub 覆盖；不能仅凭总 Star 认定增长快。",
        "- Star 以 UTC 日期每日最后一次观测为快照；7/30天净增 = 当前观测值 − 对应日期快照，不是精确168/720小时窗口。缺少基线显示数据不足，负增长保留。",
        "- 首轮增长两项计0分，不将缺失权重分摊到其他项。创新性是待复核初筛，自动评分最高4/10；竞争对照候选不代表已验证的直接竞争关系。",
        "- 活跃度统计为近30天内默认分支已观测提交、最近有更新的 Issue/PR 数和发布数。分页截断或陈旧数据标为“至少”；更新数不等于新增数，不将 PR 当 Issue 重复计数。",
        "- API 搜索结果来自索引，可能滞后于仓库详情页；来源为搜索 API 的 Star 是该索引观测值。未抓取的完整技术栈、未证实的用户规模不作事实陈述。",
        "- 商业许可初筛依据 LICENSE 与 SPDX；GitHub 的许可证检测不涵盖依赖、商标及模型权重。具体场景须核对原文条款。",
        "- 同类日报/周报分别去重：上次分析后发布的新 Release、已知 LICENSE 变化，或 Star 增加 max(20,上次推荐Star的5%) 才再次推荐。仅新增提交数量或README变化不会触发重复推荐。",
        "- 最近采集状态：%s；断点与错误见 runs 表及 logs/radar.log。" % (last_run["status"] if last_run else "尚无采集运行"), ""]
    if len(selected) < target_count:
        lines.extend(["> 本期证据充分且符合去重规则的项目不足 %s 个，实际展示 %s 个。补足数量不能优先于证据真实性与不重复推荐。" % (target_count, len(selected)), ""])
    for n, item in enumerate(selected, 1):
        lines.extend([render_item(item, n, kind), ""])
    lines.extend(["## 方法与原始规范", "",
        "评分规则见 [评分说明](https://github.com/luoc9628-tech/github-radar/blob/main/docs/scoring.md)。",
        "[GitHub Search](https://docs.github.com/en/rest/search/search)、[分页与缓存/重试](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)、[Issue 与 PR 语义](https://docs.github.com/en/rest/issues/issues)、[LICENSE 检测边界](https://docs.github.com/en/rest/licenses/licenses)。", ""])
    content = "\n".join(lines)
    target = Path(root) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".radar-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    with db.conn:
        db.conn.execute("INSERT OR REPLACE INTO reports VALUES(?,?,?,?,?)",
            (relative, kind, stamp(now), hashlib.sha256(content.encode()).hexdigest(), dumps(selected)))
        db.conn.execute("DELETE FROM recommendations WHERE path=?", (relative,))
        for item in selected:
            db.conn.execute("INSERT INTO recommendations VALUES(?,?,?,?,?)",
                (kind, item["id"], relative, item["observed_at"], dumps(item["fingerprint"])))
    return {"path": str(target), "selected": len(selected), "target": target_count, "suppressed": suppressed}


def verify_reports(db, root):
    errors, checked = [], 0
    source_matches, source_unavailable = 0, 0
    # Match original response bodies when still in the conditional cache. Older
    # reports remain verifiable through observations even after cache replacement.
    cache_evidence = {}
    for row in db.conn.execute("SELECT checked_at,payload FROM api_cache"):
        data = json.loads(row["payload"])
        candidates = data.get("items", [data]) if isinstance(data, dict) else []
        for meta in candidates:
            if isinstance(meta, dict) and "stargazers_count" in meta:
                cache_evidence[(meta["id"], row["checked_at"])] = (meta["stargazers_count"], meta["forks_count"])
    for report in db.conn.execute("SELECT * FROM reports"):
        path = Path(root) / report["path"]
        if not path.exists():
            errors.append("缺少报告 " + report["path"])
            continue
        content = path.read_text(encoding="utf-8")
        if hashlib.sha256(content.encode()).hexdigest() != report["content_hash"]:
            errors.append("报告文件校验和不匹配 " + report["path"])
        for item in json.loads(report["manifest"]):
            checked += 1
            obs = db.conn.execute("SELECT * FROM observations WHERE repo_id=? AND observed_at=?", (item["id"], item["observed_at"])).fetchone()
            if not obs or obs["stars"] != item["stars"] or obs["forks"] != item["forks"]:
                errors.append("Star/Fork 与实际观测不匹配 %s" % item["id"])
            raw = cache_evidence.get((item["id"], item["observed_at"]))
            if raw:
                if raw != (item["stars"], item["forks"]):
                    errors.append("原始API响应与报告不匹配 %s" % item["id"])
                else:
                    source_matches += 1
            else:
                source_unavailable += 1
            for days in (7, 30):
                g = item["growth"][str(days)]
                baseline = db.conn.execute("SELECT stars FROM observations WHERE repo_id=? AND observed_at=?",
                    (item["id"], g["baseline_observed_at"])).fetchone() if g["baseline_observed_at"] else None
                expected = item["stars"] - baseline["stars"] if baseline else None
                if expected != g["delta"]:
                    errors.append("增长指标不匹配 %s/%s" % (item["id"], days))
            if round(sum(item["scores"].values()), 1) != item["score"] or any(not 0 <= item["scores"][k] <= v for k,v in WEIGHTS.items()):
                errors.append("评分越界或加总错误 %s" % item["id"])
            marker = "<!-- radar-id:%s -->" % item["id"]
            if marker not in content:
                errors.append("缺少项目正文 %s" % item["id"])
                continue
            section = re.split(r"\n## \d+\.", content.split(marker, 1)[1])[0]
            required = ["- 当前 Star：**%s**；Fork：%s" % (format(item["stars"], ","), format(item["forks"], ",")),
                        growth_line(item, 7), growth_line(item, 30), "- 综合评分：**%.1f/100**" % item["score"], item["url"]]
            if any(part not in section for part in required):
                errors.append("报告可见指标与数据库不一致 %s" % item["id"])
    integrity = db.conn.execute("PRAGMA integrity_check").fetchone()[0]
    foreign = db.conn.execute("PRAGMA foreign_key_check").fetchall()
    if integrity != "ok" or foreign:
        errors.append("SQLite 完整性检查失败")
    return {"ok": not errors, "verified_items": checked, "source_cache_matches": source_matches,
            "source_cache_unavailable": source_unavailable, "errors": errors, "database_integrity": integrity, **db.stats()}
