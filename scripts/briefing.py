"""Read reviewed public news and the dated comparison snapshot. No network calls."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlsplit

INBOX = Path(__file__).resolve().parents[1] / "data" / "realtime-model-trigger.txt"
BASELINES = {
    "text": "文本 · 小说｜Gemini 4 Carbon (High)",
    "image": "图片｜Nano Banana 3",
    "video": "视频｜Seedance 2.0",
}
OFFICIAL = {
    "openai.com", "anthropic.com", "claude.com", "google", "google.com",
    "deepseek.com", "kimi.com", "moonshot.cn", "qwen.ai", "alibabacloud.com",
    "aliyun.com", "happywan.com", "wan.video", "bytedance.com", "volcengine.com",
    "capcut.com", "jimeng.jianying.com", "tencent.com", "hunyuan.qq.com", "z.ai",
    "bigmodel.cn", "klingai.com", "kling.ai", "kuaishou.com", "minimax.io",
    "minimaxi.com", "hailuoai.video", "vidu.com", "vidu.cn", "pixverse.ai",
    "midjourney.com", "runway.com", "runwayml.com", "lumalabs.ai", "luma.ai",
    "bfl.ai", "adobe.com", "stability.ai", "mistral.ai", "meta.com", "x.ai",
    "nvidia.com", "microsoft.com", "microsoft.ai", "ideogram.ai", "recraft.ai",
}
SOCIAL = {"mp.weixin.qq.com", "douyin.com", "xiaohongshu.com", "xhslink.com"}
PUBLISHERS = {
    "github.com": {"openai", "anthropics", "google", "google-deepmind", "qwenlm",
                   "deepseek-ai", "tencent-hunyuan", "wan-video", "thudm", "zai-org",
                   "bytedance", "pixverseai", "black-forest-labs", "moonshotai"},
    "huggingface.co": {"openai", "google", "qwen", "deepseek-ai", "tencent",
                       "wan-ai", "zai-org", "black-forest-labs", "moonshotai"},
}


def matches(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def link(value, *, official=False):
    if not isinstance(value, str) or len(value) > 450 or re.search(r'[\s<>()\[\]\\]', value):
        raise ValueError("链接格式无效")
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.netloc != host or "." not in host
            or not re.fullmatch(r"[a-z0-9.-]+", host) or not parsed.path.strip("/")
            or "open-apis/bot" in value or re.search(r'(?i)(?:token|signature|secret|key)=', value)):
        raise ValueError("需要不带密钥的公开 HTTPS 原文链接")
    if official:
        owner = parsed.path.strip("/").split("/")[0].lower()
        if matches(host, SOCIAL) or not (
            matches(host, OFFICIAL) or owner in PUBLISHERS.get(host, set())
        ):
            raise ValueError("需提供已支持的厂商官网或官方项目原文")
    return value


def plain(value, limit=240):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or re.search(r'[\x00-\x1f<>\[\]]|https?://|@all', value, re.I)):
        raise ValueError("内容必须是规定长度内的单行纯文本")
    return value.strip()


def links(values):
    if not isinstance(values, dict) or len(values) > 6:
        raise ValueError("来源最多六个")
    return {plain(label, 24): link(url) for label, url in values.items()}


def read_inbox():
    if not INBOX.is_file():
        return {}
    raw = INBOX.read_text(encoding="utf-8").strip()
    if not raw.startswith("{"):  # Legacy manual scan markers.
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("events"), list):
        raise ValueError("无法识别的核实记录格式")
    return data


def comparison_lines(snapshot, *, report_url=None):
    if not snapshot:
        return []
    lines = [] if report_url else ["**模型对比｜相对固定基线的分差**"]
    labels = {"text": "写小说", "image": "做图片", "video": "做视频"}
    for key, name in BASELINES.items():
        section = snapshot[key]
        day = date.fromisoformat(section["date"])
        scores = plain(section["scores"], 340)
        advice = plain(section["application"], 220)
        sources = links(section["links"])
        if not sources:
            raise ValueError("对比必须注明来源")
        if report_url:
            lines.append(f"**{labels[key]}**　{advice}")
            continue
        refs = " · ".join(f"[{label}]({url})" for label, url in sources.items())
        lines.append(f"**{name}**\n{scores}\n{advice}\n{day} · {refs}")
    if report_url:
        lines.append(f"[查看各模型的分数、评测日期和来源]({report_url})")
        return lines
    lines.append("分差为同一榜单内的偏好分之差，不能换算为生产合格率。日期为各组数据的核验或榜单日期。")
    return lines


def load_comparison(log, *, report_url=None):
    try:
        return comparison_lines(read_inbox().get("comparison"), report_url=report_url)
    except (KeyError, TypeError, ValueError) as exc:
        log(f"对比数据未通过校验，保留原快讯：{type(exc).__name__}")
        return []


def append_comparison(elements, log, report_day, *, realtime=False):
    folder = "realtime-models/" if realtime else ""
    url = f"https://github.com/2735298908-dev/AIan/blob/main/reports/{folder}{report_day.isoformat()}.md"
    lines = load_comparison(log, report_url=url)
    if lines:
        elements.append({"tag": "hr"})
        elements.extend({"tag": "markdown", "content": line} for line in lines)


def reviewed_row(event, now, days):
    if not isinstance(event, dict) or event.get("verified") is not True or event["level"] not in ("S", "A"):
        raise ValueError("只接收已核实的 S/A 级事件")
    day = date.fromisoformat(event["date"])
    if not now.date() - timedelta(days=days - 1) <= day <= now.date():
        return None
    lane = event["category"]
    if lane not in BASELINES or event["kind"] not in ("release", "update", "evaluation"):
        raise ValueError("类别或事件类型无效")
    url = link(event["official"], official=True)
    references = links(event["links"])
    if not all(re.search(r"\w", event[k]) for k in ("original_title", "model")):
        raise ValueError("缺少模型名或原文标题")
    if event["kind"] == "evaluation" and not references:
        raise ValueError("评测必须提供评测原文")
    event_id = plain(event["id"], 100)
    if not re.fullmatch("[a-z0-9][a-z0-9._-]+", event_id):
        raise ValueError("事件标识无效")
    return {
        "event_id": event_id, "kind": event["kind"], "importance": event["level"],
        "model_or_product": plain(event["model"], 70), "version": "",
        "platform": plain(event["vendor"], 40), "type": lane,
        "title": plain(event["title"], 100), "original_title": plain(event["original_title"], 260),
        "url": url, "published_at": datetime.combine(day, time.min, now.tzinfo).isoformat(),
        "capability_change": plain(event["change"]), "evaluation_basis": plain(event["evidence"]),
        "pm_judgement": plain(event["vs_baseline"]), "recommended_action": plain(event["action"]),
        "evidence_links": references,
    }


def pending_events(history, daily, now, days, normalize, key, log):
    try:
        events = read_inbox().get("events", [])
    except (ValueError, TypeError) as exc:
        log(f"核实记录读取失败，继续常规扫描：{type(exc).__name__}")
        return []
    prior = history["notifications"] + daily["items"]
    ids = {x.get("event_id") for x in prior}
    urls = {normalize(x["url"]) for x in prior if x.get("url")}
    titles = {x.get("title_key") or key(x.get("original_title", "")) for x in prior}
    models = {key(x.get("model_or_product", "")) for x in prior if x.get("kind", "release") == "release"}
    pending = []
    for i, event in enumerate(events):
        try:
            row = reviewed_row(event, now, days)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            log(f"核实记录第 {i + 1} 条未通过校验，已跳过：{type(exc).__name__}")
            continue
        if not row or row["event_id"] in ids:
            continue
        url, title, model = normalize(row["url"]), key(row["original_title"]), key(row["model_or_product"])
        if row["kind"] == "release" and (url in urls or title in titles or model in models):
            continue
        if row["kind"] == "update" and (url in urls or title in titles):
            continue
        if row["kind"] == "evaluation":
            # A genuinely new test may refer to a previously announced release.
            test_url = normalize(row["evidence_links"].get("评测原文", ""))
            if not test_url or any(
                key(x.get("model_or_product", "")) == model and
                normalize(x.get("evidence_links", {}).get("评测原文", "")) == test_url
                for x in prior + pending
            ):
                continue
        ids.add(row["event_id"])
        urls.add(url)
        titles.add(title)
        if row["kind"] == "release":
            models.add(model)
        pending.append(row)
    return pending
