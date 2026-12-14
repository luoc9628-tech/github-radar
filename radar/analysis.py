"""Transparent conservative heuristics; commercial claims remain hypotheses."""
import json
import math
import re
from datetime import timedelta

from .collector import eligible
from .util import digest, parse_time, utcnow, year_ago

PROFILES = [
    {"name": "AI Agent 与流程自动化", "pattern": r"agent|automation|workflow|orchestrat|mcp",
     "problem": "降低多步骤任务的人工操作与系统集成成本",
     "value": "若能稳定完成目标流程，可减少重复操作；实际节省时间和成功率仍需用户试点验证",
     "extension": "用 Codex 增加一个明确业务场景的连接器、权限控制和任务审计；先建立失败重试与回归用例",
     "business": "面向细分行业提供托管、连接器和实施服务，验证客户是否愿意为可靠性与集成付费",
     "difficulty": "中高：工具调用可靠性、状态恢复、提示注入防护和外部 API 变更需要专门验证",
     "risk": "模型费用、错误工具调用、敏感数据外发、权限边界和上游接口变化",
     "competitors": [("n8n", "https://github.com/n8n-io/n8n"), ("Dify", "https://github.com/langgenius/dify"), ("Langflow", "https://github.com/langflow-ai/langflow")]},
    {"name": "AI 多媒体处理", "pattern": r"video|image|audio|speech|tts|diffusion|vision|render|music",
     "problem": "降低图像、视频或音频生产与处理的操作门槛",
     "value": "若输出质量和处理速度达标，可服务内容生产；README 展示不能替代真实素材测试",
     "extension": "用 Codex 增加批处理队列、可复现参数、失败恢复和 API 封装；单独测算推理成本",
     "business": "按用量收费的托管处理、团队素材流程和行业模板；先测单任务毛利与版权约束",
     "difficulty": "高：推理资源、模型兼容、效果评测和素材处理链需要领域经验",
     "risk": "显存与 GPU 成本、模型权重许可、素材版权、效果波动和第三方服务依赖",
     "competitors": [("ComfyUI", "https://github.com/Comfy-Org/ComfyUI"), ("FFmpeg", "https://github.com/FFmpeg/FFmpeg"), ("Remotion", "https://github.com/remotion-dev/remotion")]},
    {"name": "低代码与开发者工具", "pattern": r"developer|low.code|code|cli|sdk|framework|database|debug|terminal|ide|deploy|programming",
     "problem": "减少开发、部署或内部工具搭建中的重复工程工作",
     "value": "若兼容既有工程流程，可降低交付成本；需以真实项目测量接入时间和维护负担",
     "extension": "用 Codex 完善一种主流语言或框架的适配、测试、诊断和文档；保持公共 API 兼容",
     "business": "团队协作、企业集成、托管与支持服务；先确认开源免费功能与付费边界",
     "difficulty": "中高：兼容性、扩展接口、数据迁移和开发者体验决定维护成本",
     "risk": "上游框架变化、生态锁定、迁移成本、供应链依赖和企业支持投入",
     "competitors": [("Appsmith", "https://github.com/appsmithorg/appsmith"), ("ToolJet", "https://github.com/ToolJet/ToolJet"), ("Supabase", "https://github.com/supabase/supabase")]},
    {"name": "SaaS、桌面与效率软件", "pattern": r"saas|desktop|productivity|app|web|platform|workspace|notes|browser|self.host",
     "problem": "将分散的日常业务或个人操作整合到专用软件中",
     "value": "若能持续完成高频任务，可提高工作效率；需通过留存与任务完成时间验证",
     "extension": "用 Codex 增加特定用户群的导入导出、备份、权限与本地化；先完成一个端到端任务",
     "business": "托管版本、团队空间与垂直行业交付；验证替代现有工具的意愿与获客成本",
     "difficulty": "中：账户体系、数据安全、跨平台打包和升级迁移是关键成本",
     "risk": "同质化竞争、隐私与数据丢失、跨平台兼容和持续获客成本",
     "competitors": [("Appwrite", "https://github.com/appwrite/appwrite"), ("AFFiNE", "https://github.com/toeverything/AFFiNE"), ("AppFlowy", "https://github.com/AppFlowy-IO/AppFlowy")]}
]
FALLBACK = {**PROFILES[-1], "name": "其他新兴开源软件", "problem": "公开描述中指出的专门任务（仍需人工确认目标用户）"}
# More specific product situations take priority over broad keyword families.
SPECIFIC = [
    {**PROFILES[2], "name": "逆向分析助手", "pattern": r"reverse.engineer|native.binar",
     "problem": "辅助理解应用行为与二进制程序，减少人工整理逆向线索的时间",
     "extension": "用 Codex 增加分析会话导出、证据引用与只读工具适配；对固定样本集建立可复现的分析验收",
     "business": "面向合法授权的软件兼容、遗留系统维护与安全研究提供报告和集成服务；先验证专家是否认可证据准确性",
     "difficulty": "高：二进制语义、运行时行为和反编译结果均可能被模型误读",
     "risk": "分析幻觉、目标软件授权与条款、敏感样本处理以及底层分析工具依赖",
     "competitors": [("Ghidra", "https://github.com/NationalSecurityAgency/ghidra"), ("Rizin", "https://github.com/rizinorg/rizin")]},
    {**PROFILES[0], "name": "Agent 计算与隔离环境", "pattern": r"give.your.agent.a.computer|sandbox|virtual.filesystem",
     "problem": "为Agent提供可持久保存文件和执行状态的计算环境",
     "extension": "用 Codex 增加会话快照、租户配额、文件导出和资源计费；重点测试异常终止后的状态一致性",
     "business": "Agent开发团队的托管工作区与环境管理；先测存储、计算和恢复成本，再验证付费需求",
     "difficulty": "高：隔离边界、文件同步、状态持久化与云服务依赖需要专项验证",
     "risk": "租户隔离失效、资源滥用、云供应商绑定和状态同步丢失",
     "competitors": [("E2B", "https://github.com/e2b-dev/E2B"), ("Daytona", "https://github.com/daytonaio/daytona")]},
    {**PROFILES[2], "name": "代码差异审阅", "pattern": r"diff.viewer|review.first|code.review",
     "problem": "帮助开发者在终端中审阅Agent生成的代码差异",
     "extension": "用 Codex 增加审阅标记导出、团队规则和大文件降级策略；用有已知缺陷的补丁集测量漏审率",
     "business": "团队审阅流程集成与企业规则适配；必须验证是否比现有Git工具节省审阅时间",
     "competitors": [("delta", "https://github.com/dandavison/delta"), ("lazygit", "https://github.com/jesseduffield/lazygit")]},
    {**PROFILES[0], "name": "编程Agent工作流与技能", "pattern": r"agent.harness|coding.agents|claude.code|agent.skills",
     "problem": "为编程Agent补充可复用的工作步骤、技能与质量约束",
     "extension": "用 Codex 针对一个团队技术栈编写可测试的技能与验收清单，并比较使用前后的任务完成率和审阅返工量",
     "business": "面向研发团队提供技能适配、内部规范集成与效果评测服务；规则内容容易复制，需要用实测收益建立差异",
     "risk": "技能中指令与团队政策冲突、模型版本敏感、工具权限扩大和提示内容同质化",
     "competitors": [("Superpowers", "https://github.com/obra/superpowers"), ("Claude Code", "https://github.com/anthropics/claude-code")]},
    {**PROFILES[2], "name": "网站公开情报检查", "pattern": r"osint|reconnaissance|web.check",
     "problem": "汇总网站公开配置、证书、DNS和技术线索，减少逐项查询工作",
     "extension": "用 Codex 增加自有域名观察名单、配置变化对比、证据时间与导出报告；避免将自动更新时间当新功能",
     "business": "为企业自有网站提供配置巡检与变更报告；先确认查询覆盖与第三方接口成本",
     "risk": "公开数据不完整、外部查询服务限额、重复采集噪声以及目标站点请求边界",
     "competitors": [("Web-Check", "https://github.com/Lissy93/web-check"), ("SpiderFoot", "https://github.com/smicallef/spiderfoot")],
     "difficulty": "中：主要成本在数据来源稳定性、结果解释与对比去噪"},
    {**PROFILES[1], "name": "本地语音生产工具", "pattern": r"voice.clon|voice.design|dubbing|voicestudio",
     "problem": "将配音、转录和语音生成任务整合为本地处理流程",
     "extension": "用 Codex 增加术语词典、批量任务和字幕校对；以真实中文素材评测音质、错误率和资源占用",
     "business": "本地隐私场景下的配音与内容制作工作站；先核对声音授权、模型许可和单位音频成本",
     "risk": "声音授权与冒用、模型权重许可、GPU资源和跨语言质量波动",
     "competitors": [("Chatterbox", "https://github.com/resemble-ai/chatterbox"), ("Whisper", "https://github.com/openai/whisper")]},
    {**PROFILES[3], "name": "桌面启动器", "pattern": r"launcher|spotlight|raycast",
     "problem": "通过键盘统一访问应用、文件与常用操作",
     "extension": "用 Codex 增加一个高频本地应用连接器及可导出的快捷动作；分别验证各操作系统权限与性能",
     "business": "面向特定岗位的工作流插件与企业分发支持；需确认GPL等许可对插件与分发方案的影响",
     "risk": "系统权限、剪贴板隐私、跨平台兼容和用户迁移成本",
     "competitors": [("Flow Launcher", "https://github.com/Flow-Launcher/Flow.Launcher"), ("Ulauncher", "https://github.com/Ulauncher/Ulauncher")]},
    {**PROFILES[3], "name": "桌面音乐客户端", "pattern": r"music.desktop|音乐播放|音乐客户端",
     "problem": "整合本地与在线音乐的检索、播放及桌面交互",
     "extension": "用 Codex 完善本地曲库索引、播放列表迁移与无障碍快捷键；对在线来源逐项核查授权与稳定性",
     "business": "个人曲库管理、桌面体验定制与支持服务；音乐内容本身的商业权利需要另行取得",
     "risk": "在线音乐来源授权、第三方接口变动、隐私与跨平台媒体播放兼容",
     "competitors": [("Feishin", "https://github.com/jeffvli/feishin"), ("Strawberry", "https://github.com/strawberrymusicplayer/strawberry")]}
]
WEIGHTS = {"Star 增长": 25, "开发活跃": 20, "二次开发可行性": 20, "商业化潜力": 15, "开源许可": 10, "创新性": 10}


def license_assessment(spdx, license_detail):
    """Deliberately limited classification, never infer commercial rights from visibility."""
    if not license_detail or license_detail.get("missing") or license_detail.get("truncated"):
        return 0, "未获取完整 LICENSE，商业使用权限待核实；暂不据此进行闭源再分发或托管决策"
    if spdx in ("MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "0BSD", "Unlicense", "CC0-1.0"):
        return 10, "已识别为宽松许可，通常允许商业使用；仍需遵守署名、声明和适用专利条款，并核查依赖、商标与模型权重"
    if spdx and (spdx.startswith("AGPL-") or spdx.startswith("GPL-") or spdx.startswith("LGPL-") or spdx == "MPL-2.0"):
        return 6, "允许商业使用的开源许可，但分发、链接或网络服务可能触发对应的源码开放等义务；具体方案待逐条核对"
    return 0, "未识别、自定义或受限许可：预期商业场景权限未知；不能把源码可见视为允许商业使用"


def readme_evidence(content):
    candidates = []
    content = re.sub(r"```[\s\S]*?```", "", content)
    for block in re.split(r"\n\s*\n", content):
        if block.count("](") >= 3 or re.search(r"<[^>]+>|!\[|badge|shields.io|copyright|license", block, re.I):
            continue
        line = " ".join(raw.strip() for raw in block.splitlines() if not raw.lstrip().startswith("#"))
        line = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"^[>*\-\s\d.]+", "", line).strip()
        if 35 <= len(line) <= 1800 and not re.search(r"https?://|^\[", line):
            candidates.append(line[:260])
        if len(candidates) == 3:
            break
    return candidates


def noisy_commit(message):
    return bool(re.search(r"auto.update.*(?:readme|timestamp)|update.*timestamp|^chore\(deps\)|^build\(deps\)|^docs(?:\(|:)|^Merge (?:pull request|branch)", message, re.I))


def analyze_repo(db, row, now=None):
    now = now or utcnow()
    meta = json.loads(row["metadata"])
    repo_id = row["id"]
    details = {kind: db.detail(repo_id, kind) for kind in ("readme", "license", "commits", "issues", "releases")}
    readme = (details["readme"] or {}).get("payload", {})
    lic = (details["license"] or {}).get("payload", {})
    description = meta.get("description") or "仓库未提供简介"
    signals = " ".join([meta["full_name"], description, " ".join(meta.get("topics") or [])]).lower()
    profile = next((p for p in SPECIFIC + PROFILES if re.search(p["pattern"], signals)), FALLBACK)
    readme_text = readme.get("text", "")
    window = now - timedelta(days=30)
    activity = {kind: [] for kind in ("commits", "issues", "releases")}
    for event in db.conn.execute("SELECT * FROM activity WHERE repo_id=?", (repo_id,)):
        if event["kind"] in activity:
            activity[event["kind"]].append({**json.loads(event["payload"]), "_updated": event["updated_at"]})
    commits = [e for e in activity["commits"] if parse_time(e["date"]) >= window]
    effective_commits = [e for e in commits if not noisy_commit(e["message"])]
    issues = [e for e in activity["issues"] if parse_time(e["updated_at"]) >= window]
    releases = [e for e in activity["releases"] if e.get("published_at") and parse_time(e["published_at"]) >= window and not e.get("draft")]
    latest_commit = max(activity["commits"], key=lambda e: e["date"], default=None)
    latest_release = max((e for e in activity["releases"] if e.get("published_at")), key=lambda e: e["published_at"], default=None)
    day = row["observed_at"][:10]
    growth = {str(d): db.growth(repo_id, day, d, meta["stargazers_count"]) for d in (7, 30)}
    spdx = lic.get("spdx") or (meta.get("license") or {}).get("spdx_id") or "UNKNOWN"
    license_score, permission = license_assessment(spdx, lic)
    growth_score = 0
    for days, cap, scale in (("7", 15, 100), ("30", 10, 300)):
        delta = growth[days]["delta"]
        if delta is not None and delta > 0:
            growth_score += min(cap, round(cap * math.log1p(delta) / math.log1p(scale), 1))
    latest_effective = max(effective_commits, key=lambda e: e["date"], default=None)
    recency = (now - parse_time(latest_effective["date"])).total_seconds() / 86400 if latest_effective else float("inf")
    active = (8 if recency <= 7 else 5 if recency <= 30 else 0) + min(4, len(effective_commits) // 3) + min(4, len(issues) // 2) + min(4, len(releases) * 2)
    deployment = bool(re.search(r"docker|self.host|deploy|安装|部署", readme_text, re.I))
    integration = bool(re.search(r"\bapi\b|\bsdk\b|plugin|extension|插件", readme_text, re.I))
    feasibility = (4 if len(readme_text) >= 500 else 1 if readme_text else 0) + (4 if meta.get("language") else 0) + (4 if deployment else 0) + (4 if license_score else 0) + (4 if recency <= 30 else 0)
    commercial = (5 if profile is not FALLBACK else 1) + (3 if deployment else 0) + (3 if integration else 0) + (4 if license_score == 10 else 2 if license_score else 0)
    # Novelty cannot be established through static API evidence alone: maximum 4/10.
    innovation = (2 if profile is not FALLBACK else 0) + (2 if re.search(r"novel|unique|first|创新|独特", description, re.I) else 0)
    scores = dict(zip(WEIGHTS, (round(growth_score, 1), active, feasibility, commercial, license_score, innovation)))
    missing = [k for k, detail in details.items() if not detail or detail["payload"].get("missing")]
    stale = [k for k, detail in details.items() if detail and (now - parse_time(detail["fetched_at"])).total_seconds() > 48 * 3600]
    counts = {"commits": len(commits), "noise_commits": len(commits) - len(effective_commits), "issues": sum(e["type"] == "issue" for e in issues),
              "prs": sum(e["type"] == "pr" for e in issues), "releases": len(releases)}
    mature = parse_time(meta["created_at"]).date() < year_ago(now.date())
    sources = {"repository": meta["html_url"], "metadata_api": row["source"],
               "commits": meta["html_url"] + "/commits/" + (meta.get("default_branch") or "HEAD"),
               "issues": meta["html_url"] + "/issues", "prs": meta["html_url"] + "/pulls",
               "releases": meta["html_url"] + "/releases",
               "readme": readme.get("url") or meta["html_url"] + "#readme",
               "license": lic.get("url") or meta["html_url"]}
    fingerprint = {"stars": meta["stargazers_count"], "commits": sorted(e["sha"] for e in commits),
                   "release": latest_release.get("id") if latest_release else None,
                   "release_published_at": latest_release.get("published_at") if latest_release else None,
                   "evaluated_at": now.isoformat(),
                   "license": digest({"text": lic.get("text"), "spdx": spdx})
                   if details["license"] and not lic.get("missing") and not lic.get("truncated") else None}
    return {"id": repo_id, "name": meta["full_name"], "url": meta["html_url"], "stars": meta["stargazers_count"],
            "forks": meta["forks_count"], "created_at": meta["created_at"], "observed_at": row["observed_at"],
            "day": day, "growth": growth, "scores": scores, "score": round(sum(scores.values()), 1),
            "language": meta.get("language") or "未知", "description": description,
            "readme_evidence": readme_evidence(readme_text), "profile": profile,
            "spdx": spdx, "license_assessment": permission, "counts": counts,
            "latest_commit": latest_commit, "latest_release": latest_release,
            "details": {k: {"complete": bool(v["complete"]), "fetched_at": v["fetched_at"],
                            "missing": v["payload"].get("missing", False)} if v else None for k,v in details.items()},
            "missing": missing, "stale": stale, "mature": mature, "watched": bool(row["watched"]),
            "sources": sources, "fingerprint": fingerprint, "discoveries": json.loads(row["discovery"]),
            "eligible": eligible(meta) and bool(meta.get("language")) and not bool(re.search(r"(?:^|/|[-_])(awesome|tutorials?|courses?|interview|roadmap|papers|resources)(?:$|[-_])", meta["full_name"], re.I))}


def substantive_change(previous, current):
    reasons = []
    if current["stars"] - previous["stars"] >= max(20, math.ceil(previous["stars"] * .05)):
        reasons.append("Star 净增达到 max(20,上次推荐时的5%)")
    release_newer = (previous.get("evaluated_at") and current.get("release_published_at") and
                     parse_time(current["release_published_at"]) > parse_time(previous["evaluated_at"]))
    if current["release"] and previous["release"] != current["release"] and release_newer:
        reasons.append("出现新的 Release 记录")
    if current["license"] and previous["license"] and previous["license"] != current["license"]:
        reasons.append("LICENSE 发生变化，需重新核查商业使用条件")
    return reasons
