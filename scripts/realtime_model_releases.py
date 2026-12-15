#!/usr/bin/env python3
"""Push important same-day AI model and product releases to Feishu."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any

import briefing
from ai_news_agent import (
    FILTER_RULE_VERSION,
    MAX_CANDIDATES,
    REPORT_TZ,
    ROOT,
    NewsItem,
    analyze,
    collect_source,
    deduplicate,
    duplicate_quality_key,
    escape_markdown,
    evidence_links,
    is_multimodal_relevant,
    is_model_relevant,
    load_history,
    load_sources,
    log,
    normalize_url,
    send_feishu,
    title_key,
)


HISTORY_FILE = ROOT / "data" / "realtime_model_history.json"
REPORTS_DIR = ROOT / "reports" / "realtime-models"
PUSH_LEVELS = {
    level.strip().upper()
    for level in os.getenv("REALTIME_PUSH_LEVELS", "S,A").split(",")
    if level.strip()
}
REALTIME_LOOKBACK_DAYS = max(1, int(os.getenv("REALTIME_LOOKBACK_DAYS", "14")))


def empty_history() -> dict[str, Any]:
    return {"version": 1, "updated_at": "", "seen": [], "notifications": []}


def load_realtime_history() -> dict[str, Any]:
    if not HISTORY_FILE.exists():
        return empty_history()
    try:
        payload = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError("实时历史不可用，暂停发送以防重发") from exc
    if not isinstance(payload.get("seen"), list):
        payload["seen"] = []
    if not isinstance(payload.get("notifications"), list):
        raise ValueError("缺少有效的实时推送记录")
    return payload


def new_candidates(
    items: list[NewsItem], history: dict[str, Any]
) -> list[NewsItem]:
    # Previously pushed notifications must never be sent twice. Unpushed items
    # are reconsidered once when the filter version changes, which prevents a
    # stale strict rule from permanently hiding useful multimodal updates.
    notified_urls = {record.get("url", "") for record in history["notifications"]}
    notified_titles = {
        record.get("title_key") or title_key(record.get("original_title", ""))
        for record in history["notifications"]
    }
    current_seen = [
        record for record in history["seen"]
        if record.get("rule_version") == FILTER_RULE_VERSION
    ]
    seen_urls = {record.get("url", "") for record in current_seen}
    seen_titles = {record.get("title_key", "") for record in current_seen}
    run_urls: set[str] = set()
    run_titles: set[str] = set()
    result: list[NewsItem] = []
    for item in sorted(items, key=duplicate_quality_key, reverse=True):
        url = normalize_url(item.url)
        key = title_key(item.title)
        if (
            not url
            or not key
            or url in notified_urls
            or key in notified_titles
            or url in seen_urls
            or key in seen_titles
            or url in run_urls
            or key in run_titles
        ):
            continue
        run_urls.add(url)
        run_titles.add(key)
        result.append(item)
    return result


def build_feishu_payload(items: list[dict[str, Any]], checked_at: datetime) -> dict[str, Any]:
    elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": (
                f"⏱️ **发现时间：** {checked_at.strftime('%Y-%m-%d %H:%M')}（UTC+8）\n"
                f"📊 **重大动态：** {len(items)} 条\n"
                "原厂核实 · 跨来源去重 · 卡片下方附选型对比"
            ),
        },
        {"tag": "hr"},
    ]
    for index, item in enumerate(items, 1):
        model = item["model_or_product"]
        if item.get("version"):
            model = f"{model}（{item['version']}）"
        elements.append(
            {
                "tag": "markdown",
                "content": (
                    f"**{index}. [{item['importance']}] {escape_markdown(item['title'])}**\n"
                    f"**模型/产品：** {escape_markdown(model)}\n"
                    f"**事件日期：** {item['published_at'][:10]}（UTC+8）\n"
                    f"**核心变化：** {escape_markdown(item['capability_change'])}\n"
                    f"**评测与局限：** {escape_markdown(item.get('evaluation_basis') or '待实测')}\n"
                    f"**{'基线对比' if item.get('event_id') else 'PM 判断'}：** {escape_markdown(item['pm_judgement'])}\n"
                    f"**建议动作：** {escape_markdown(item['recommended_action'])}\n"
                    f"[查看官方来源]({item['url']}){evidence_links(item)}"
                ),
            }
        )
    if items:
        briefing.append_comparison(elements, briefing.load_comparison(log))
    elements.extend(
        [
            {"tag": "hr"},
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": "AI前沿日报 · AI 产品与模型实时雷达 · 重要结论请结合官方原文复核",
                    }
                ],
            },
        ]
    )
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "red" if any(item["importance"] == "S" for item in items) else "orange",
                "title": {
                    "tag": "plain_text",
                    "content": "AI前沿日报｜模型快讯与选型对比",
                },
            },
            "elements": elements,
        },
    }


def update_history(
    history: dict[str, Any],
    evaluated: list[NewsItem],
    selected: list[dict[str, Any]],
    now: datetime,
) -> None:
    seen_cutoff = now.astimezone(timezone.utc) - timedelta(days=30)
    notification_cutoff = now.astimezone(timezone.utc) - timedelta(days=120)

    retained_seen = []
    for record in history["seen"]:
        try:
            seen_at = datetime.fromisoformat(record.get("seen_at", ""))
        except ValueError:
            continue
        if seen_at >= seen_cutoff:
            retained_seen.append(record)
    retained_notifications = []
    for record in history["notifications"]:
        try:
            reported_at = datetime.fromisoformat(record.get("reported_at", ""))
        except ValueError:
            continue
        if reported_at >= notification_cutoff:
            retained_notifications.append(record)

    seen_at = now.astimezone(timezone.utc).isoformat()
    retained_seen.extend(
        {
            "url": normalize_url(item.url),
            "title_key": title_key(item.title),
            "seen_at": seen_at,
            "rule_version": FILTER_RULE_VERSION,
        }
        for item in evaluated
    )
    retained_notifications.extend(
        {**item, "title_key": title_key(item["original_title"]), "reported_at": seen_at}
        for item in selected
    )
    history.update(
        {
            "version": 1,
            "updated_at": seen_at,
            "seen": retained_seen,
            "notifications": retained_notifications,
        }
    )
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def save_report(history: dict[str, Any], report_day: str) -> Path | None:
    items = []
    for item in history["notifications"]:
        try:
            local_day = (
                datetime.fromisoformat(item.get("reported_at", ""))
                .astimezone(REPORT_TZ)
                .date()
                .isoformat()
            )
        except ValueError:
            continue
        if local_day == report_day:
            items.append(item)
    if not items:
        return None
    lines = [
        f"# AI 产品与模型实时动态｜{report_day}",
        "",
        "仅记录飞书已确认接收的 S/A 级动态。补发内容保留原事件日期。",
        "",
    ]
    for index, item in enumerate(items, 1):
        lines.extend(
            [
                f"## {index}. [{item['importance']}] {item['title']}",
                "",
                f"- 模型/产品：{item['model_or_product']}"
                + (f"（{item['version']}）" if item.get("version") else ""),
                f"- 事件日期：{item['published_at'][:10]}（UTC+8）",
                f"- 核心变化：{item['capability_change']}",
                f"- 评测与局限：{item.get('evaluation_basis') or '待实测'}",
                f"- {'基线对比' if item.get('event_id') else 'PM 判断'}：{item['pm_judgement']}",
                f"- 建议动作：{item['recommended_action']}",
                f"- 官方来源：{item['url']}{evidence_links(item)}",
                "",
            ]
        )
    comparison = briefing.load_comparison(log)
    if comparison:
        lines.extend(["## 固定基线对比（当日最近一次发送）", "", "\n\n".join(comparison), ""])
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{report_day}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main() -> int:
    now = datetime.now(REPORT_TZ)
    history = load_realtime_history()
    # The first run scans only today. Established monitors keep a rolling recovery
    # window so delayed feeds, workflow outages and filter fixes cannot permanently
    # hide a major launch that was first marked as seen but not notified.
    first_day = (
        now.date()
        if not history["seen"]
        else now.date() - timedelta(days=REALTIME_LOOKBACK_DAYS - 1)
    )
    start = datetime.combine(first_day, dt_time.min, REPORT_TZ)
    end = now + timedelta(minutes=10)
    sources = load_sources()

    collected: list[NewsItem] = []
    failures = 0
    with ThreadPoolExecutor(max_workers=min(10, len(sources))) as pool:
        futures = {
            pool.submit(collect_source, source, start, end): source
            for source in sources
        }
        for future in as_completed(futures):
            source = futures[future]
            try:
                collected.extend(future.result())
            except Exception as exc:  # noqa: BLE001
                failures += 1
                log(f"实时信源失败：{source['platform']} ({exc})")

    daily = load_history()
    reviewed = briefing.pending_events(
        history, daily, now, REALTIME_LOOKBACK_DAYS, normalize_url, title_key, log
    )
    reviewed = [row for row in reviewed if row["importance"] in PUSH_LEVELS]
    log(f"跨平台核验后待发送 {len(reviewed)} 条")
    candidates = [
        item
        for item in new_candidates(deduplicate(collected, daily), history)
        if is_model_relevant(item)
    ][:MAX_CANDIDATES]
    log(
        f"实时扫描 {len(sources)} 个信源，采集 {len(collected)} 条，"
        f"新增有效候选 {len(candidates)} 条；失败信源 {failures}"
    )
    if not candidates and not reviewed:
        return 0

    # Apply the same local ranking and verified summaries as the daily report.
    selected = analyze(candidates, now.date())
    sources_by_url = {normalize_url(item.url): item for item in candidates}
    selected = [
        item for item in selected
        if item.get("importance", "").upper() in PUSH_LEVELS
        and (
            item.get("importance", "").upper() == "S"
            or (
                (source := sources_by_url.get(normalize_url(item["url"]))) is not None
                and is_multimodal_relevant(source)
            )
        )
    ]

    # Prefer the reviewed version when the native crawler finds the same event.
    reviewed_urls = {normalize_url(row["url"]) for row in reviewed}
    reviewed_titles = {title_key(row["original_title"]) for row in reviewed}
    reviewed_models = {title_key(row["model_or_product"]) for row in reviewed if row["kind"] == "release"}
    selected.sort(key=lambda item: item['published_at'], reverse=True)
    selected = reviewed + [
        item for item in selected
        if normalize_url(item["url"]) not in reviewed_urls
        and title_key(item["original_title"]) not in reviewed_titles
        and title_key(item["model_or_product"]) not in reviewed_models
    ]
    if selected:
        # Keep one acknowledged card per run. Defer overflow without marking it seen.
        payload = build_feishu_payload(selected, now)
        while len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 19000:
            if len(selected) == 1:
                raise ValueError("单条飞书消息过长，请精简核实摘要")
            deferred = selected.pop()
            candidates = [item for item in candidates if normalize_url(item.url) != normalize_url(deferred["url"])]
            payload = build_feishu_payload(selected, now)
        send_feishu(payload)
    else:
        log("新增候选未达到实时 S/A 级门槛，不推送飞书")

    update_history(history, candidates, selected, now)
    report_path = save_report(history, now.date().isoformat()) if selected else None
    if report_path:
        log(f"实时动态已归档：{report_path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
