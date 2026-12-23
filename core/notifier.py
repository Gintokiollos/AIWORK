"""Digest formatter & push notifier (Webhook / SMTP Email + local digest archive fallback)."""

from __future__ import annotations

import json
import re
import smtplib
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment

from core.paths import get_exports_dir
from core.sanitize import is_safe_http_url

_JINJA_ENV = Environment(autoescape=True)


def compute_deadline_countdown(deadline_str: str, today: Optional[date] = None) -> str:
    """Compute remaining-days label (e.g. '剩餘 23 天') for a tender deadline string."""
    raw = (deadline_str or "").strip()
    if not raw:
        return ""
    ref = today or date.today()
    norm = raw.replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-").replace(".", "-")
    m = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", norm)
    if not m:
        m2 = re.search(r"(\d{1,2})-(\d{1,2})-(20\d{2})", norm)
        if not m2:
            return ""
        y, mo, d = int(m2.group(3)), int(m2.group(2)), int(m2.group(1))
    else:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        dl_date = date(y, mo, d)
    except ValueError:
        return ""
    delta = (dl_date - ref).days
    if delta > 0:
        return f"剩餘 {delta} 天"
    if delta == 0:
        return "今日截標"
    return f"已逾期 {abs(delta)} 天"


DIGEST_HTML_TPL = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"/><title>{{ title }}</title>
<style>
  body { font-family: "Microsoft JhengHei", "Segoe UI", sans-serif; color: #0f172a; background: #f8fafc; max-width: 920px; margin: 20px auto; padding: 0 18px; line-height: 1.6; }
  .sheet { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 14px; overflow: hidden; box-shadow: 0 4px 20px rgba(15,23,42,0.06); }
  .banner { background: #0f2544; color: #f8fafc; padding: 20px 24px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
  .banner h1 { margin: 0; font-size: 20px; color: #ffffff; letter-spacing: 0.5px; }
  .banner .stamp { font-size: 13px; color: #fbbf24; font-weight: 600; }
  .kpi-strip { background: #eff6ff; border-bottom: 1px solid #dbeafe; padding: 10px 24px; font-size: 13px; color: #1e40af; font-weight: 600; }
  .content { padding: 18px 24px 24px 24px; }
  .summary { background: #f8fafc; border-left: 4px solid #2563eb; border-radius: 6px; padding: 12px 14px; white-space: pre-wrap; margin: 0 0 16px 0; font-size: 14px; }
  .card { border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; border: 1px solid #e2e8f0; }
  .card-high { background: #fffbeb; border-color: #fcd34d; border-left: 5px solid #dc2626; }
  .card-med { background: #f0f9ff; border-color: #bae6fd; border-left: 5px solid #2563eb; }
  .card-news { background: #ecfdf5; border-color: #a7f3d0; border-left: 5px solid #059669; }
  .card-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; }
  .pill { display: inline-block; padding: 2px 10px; border-radius: 6px; font-size: 12px; font-weight: 700; color: #ffffff; }
  .pill-high { background: #dc2626; }
  .pill-med { background: #2563eb; }
  .pill-news { background: #059669; }
  .card-title { font-size: 15px; font-weight: 700; color: #0f172a; }
  .meta { color: #334155; font-size: 13px; margin: 4px 0; }
  .snippet { color: #475569; font-size: 13px; margin: 4px 0 8px 0; }
  .signoff { margin-top: 8px; padding-top: 8px; border-top: 1px dashed #cbd5e1; font-size: 13px; color: #0f172a; }
  .signoff span { margin-right: 16px; }
  .link { font-size: 12px; color: #1d4ed8; text-decoration: none; font-weight: 600; }
  .link:hover { text-decoration: underline; }
  @media print { body { background: #ffffff; margin: 0; } .sheet { box-shadow: none; border: none; } }
</style></head><body>
<div class="sheet">
  <div class="banner">
    <h1>{{ title }}</h1>
    <div class="stamp">產生時間：{{ generated_at }}</div>
  </div>
  <div class="kpi-strip">
    監控關鍵詞：{{ keywords }} ｜ 來源數：{{ source_count }} 個 ｜ 精選標案 {{ tenders|length }} 條 ＋ 政策新聞／資訊 {{ news_items|length }} 條 ｜ 主管審閱僅需 1 分鐘
  </div>
  <div class="content">
    <div class="summary">{{ summary }}</div>
    {% for it in tenders %}
    <div class="card {% if (it.relevance_score or 0) >= 70 %}card-high{% else %}card-med{% endif %}">
      <div class="card-head">
        <span class="pill {% if (it.relevance_score or 0) >= 70 %}pill-high{% else %}pill-med{% endif %}">
          {% if (it.relevance_score or 0) >= 70 %}高相關・建議跟進{% else %}中相關・供參考{% endif %}
        </span>
        <span class="card-title">{{ loop.index }}. {{ it.source }} — {{ it.title }}</span>
      </div>
      <div class="meta">
        {% if it.deadline %}<strong>截標日期：{{ it.deadline }}{% if it.countdown %}（{{ it.countdown }}）{% endif %}</strong> ｜ {% endif %}
        發布日期：{{ it.date or '近期' }} ｜ 相關度：{{ it.relevance_score or 0 }} 分{% if it.recommended_action %} ｜ {{ it.recommended_action }}{% endif %}
      </div>
      {% if it.snippet %}<div class="snippet">{{ it.snippet }}</div>{% endif %}
      {% if it.url and (it.url.startswith('http://') or it.url.startswith('https://')) %}
      <div><a class="link" href="{{ it.url }}" target="_blank" rel="noopener noreferrer">開啟官方公告原文 →</a></div>
      {% endif %}
      <div class="signoff">
        <strong>主管審核批示：</strong>
        <span>&#9744; 安排團隊跟進購標</span>
        <span>&#9744; 暫不跟進</span>
        <span>&#9744; 交辦備註：____________________</span>
      </div>
    </div>
    {% endfor %}

    {% for it in news_items %}
    <div class="card card-news">
      <div class="card-head">
        <span class="pill pill-news">{{ it.item_type or '政策新聞' }}</span>
        <span class="card-title">{{ it.source }} — {{ it.title }}</span>
      </div>
      <div class="meta">日期：{{ it.date or '近期' }} ｜ 相關度：{{ it.relevance_score or 0 }} 分</div>
      {% if it.snippet %}<div class="snippet">{{ it.snippet }}</div>{% endif %}
      {% if it.url and (it.url.startswith('http://') or it.url.startswith('https://')) %}
      <div><a class="link" href="{{ it.url }}" target="_blank" rel="noopener noreferrer">開啟官方原文連結 →</a></div>
      {% endif %}
    </div>
    {% endfor %}
  </div>
</div>
</body></html>"""


@dataclass
class PushResult:
    delivered: bool
    channel: str
    message: str
    digest_md_path: str = ""
    digest_html_path: str = ""


def build_digest_files(
    title: str,
    keywords: List[str],
    summary: str,
    records: List[Dict[str, Any]],
    output_dir: Optional[Path] = None,
) -> tuple[Path, Path, str]:
    """Generate 1-page Executive Daily Briefing (Markdown + printable HTML with countdown & supervisor sign-off)."""
    out_dir = Path(output_dir) if output_dir else get_exports_dir("digests")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = out_dir / f"industry_digest_{stamp}.md"
    html_path = out_dir / f"industry_digest_{stamp}.html"
    idx_f = 1
    while md_path.exists() or html_path.exists():
        md_path = out_dir / f"industry_digest_{stamp}_{idx_f:02d}.md"
        html_path = out_dir / f"industry_digest_{stamp}_{idx_f:02d}.html"
        idx_f += 1

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    kw_str = "、".join(str(k) for k in keywords) or "全部"
    top_items = [dict(r) for r in (records or []) if isinstance(r, dict)][:15]
    for it in top_items:
        it["countdown"] = compute_deadline_countdown(str(it.get("deadline") or ""))

    tenders = [
        it for it in top_items
        if (it.get("item_type") == "公開標書" or it.get("channel") == "公開標書")
    ]
    news_items = [it for it in top_items if it not in tenders]
    unique_sources = {str(it.get("source") or "").strip() for it in top_items if str(it.get("source") or "").strip()}

    md_lines = [
        f"# {title}",
        f"- 產生時間：{now_str} ｜ 監控關鍵詞：{kw_str}",
        f"- 掃描摘要：涵蓋 {len(unique_sources)} 個來源 ｜ 相關標案 {len(tenders)} 條 ＋ 政策新聞／資訊 {len(news_items)} 條",
        "",
        "## 今日重點摘要",
        summary,
        "",
    ]
    if tenders:
        md_lines.append("## 精選招標公告（供主管審核批示）")
        for idx, it in enumerate(tenders, start=1):
            score = int(it.get("relevance_score", 0) or 0)
            tier = "高相關・建議跟進" if score >= 70 else "中相關・供參考"
            dl = str(it.get("deadline") or "")
            cd = f"（{it['countdown']}）" if it.get("countdown") else ""
            dl_txt = f"｜截標：{dl}{cd}" if dl else ""
            md_lines.append(
                f"{idx}. **[{tier}｜{score}分{dl_txt}]** {it.get('source', '')} — {it.get('title', '')}"
            )
            if it.get("url"):
                md_lines.append(f"   - 官方連結：{it['url']}")
            md_lines.append("   - 主管審核批示：`[ ] 安排團隊跟進購標`  `[ ] 暫不跟進`  `[ ] 交辦備註：________`")
        md_lines.append("")
    if news_items:
        md_lines.append("## 今日相關政策新聞與行業資訊")
        for idx, it in enumerate(news_items, start=1):
            tag = it.get("item_type") or it.get("channel") or "政策新聞"
            md_lines.append(
                f"{idx}. **[{tag}]** {it.get('source', '')} — {it.get('title', '')}（{it.get('date', '')}）"
            )
            if it.get("url"):
                md_lines.append(f"   - 原文連結：{it['url']}")

    md_text = "\n".join(md_lines) + "\n"
    md_path.write_text(md_text, encoding="utf-8")

    html_text = _JINJA_ENV.from_string(DIGEST_HTML_TPL).render(
        title=title,
        generated_at=now_str,
        keywords=kw_str,
        summary=summary,
        tenders=tenders,
        news_items=news_items,
        source_count=len(unique_sources),
    )
    html_path.write_text(html_text, encoding="utf-8")
    return md_path, html_path, md_text


def push_digest(
    title: str,
    keywords: List[str],
    summary: str,
    records: List[Dict[str, Any]],
    webhook_url: str = "",
    smtp_config: Optional[Dict[str, Any]] = None,
    output_dir: Optional[Path] = None,
    timeout_seconds: int = 12,
) -> PushResult:
    """Export local digest briefing and optionally push to Webhook (WeCom/DingTalk/Feishu/Custom) or SMTP Email."""
    md_path, html_path, md_text = build_digest_files(title, keywords, summary, records, output_dir=output_dir)

    clean_webhook = (webhook_url or "").strip()
    if clean_webhook:
        if not is_safe_http_url(clean_webhook):
            return PushResult(
                delivered=False,
                channel="Webhook (已攔截)",
                message="Webhook 網址僅允許 http:// 或 https:// 協定，已保留本地簡報檔。",
                digest_md_path=str(md_path.resolve()),
                digest_html_path=str(html_path.resolve()),
            )
        try:
            # Compatible with Enterprise WeChat / DingTalk / Feishu / Generic Webhook JSON payloads
            short_body = md_text[:3500]
            payload = {
                "msgtype": "markdown",
                "markdown": {"title": title, "content": short_body, "text": short_body},
                "title": title,
                "text": short_body,
            }
            req = urllib.request.Request(
                clean_webhook,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                code = getattr(resp, "status", 200)
            return PushResult(
                delivered=True,
                channel="Webhook",
                message=f"已成功推送至 Webhook（HTTP {code}），並保留本地簡報檔。",
                digest_md_path=str(md_path.resolve()),
                digest_html_path=str(html_path.resolve()),
            )
        except Exception as exc:
            return PushResult(
                delivered=False,
                channel="Webhook (降級本地)",
                message=f"Webhook 推送異常（{exc}），已自動保留本地簡報檔供轉發。",
                digest_md_path=str(md_path.resolve()),
                digest_html_path=str(html_path.resolve()),
            )

    if smtp_config and smtp_config.get("host") and smtp_config.get("to_email"):
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = title
            msg["From"] = smtp_config.get("from_email") or smtp_config.get("username", "")
            msg["To"] = smtp_config["to_email"]
            msg.attach(MIMEText(md_text, "plain", "utf-8"))
            msg.attach(MIMEText(html_path.read_text(encoding="utf-8"), "html", "utf-8"))
            port = int(smtp_config.get("port", 587))
            with smtplib.SMTP(smtp_config["host"], port, timeout=timeout_seconds) as server:
                if smtp_config.get("use_tls", True):
                    server.starttls()
                if smtp_config.get("username") and smtp_config.get("password"):
                    server.login(smtp_config["username"], smtp_config["password"])
                server.send_message(msg)
            return PushResult(
                delivered=True,
                channel="SMTP 郵件",
                message=f"已成功寄送簡報至 {smtp_config['to_email']}，並保留本地簡報檔。",
                digest_md_path=str(md_path.resolve()),
                digest_html_path=str(html_path.resolve()),
            )
        except Exception as exc:
            return PushResult(
                delivered=False,
                channel="SMTP (降級本地)",
                message=f"郵件寄送異常（{exc}），已自動保留本地簡報檔。",
                digest_md_path=str(md_path.resolve()),
                digest_html_path=str(html_path.resolve()),
            )

    return PushResult(
        delivered=True,
        channel="本地簡報匯出",
        message="未填寫遠端 Webhook／郵件伺服器，已產生完整 Markdown 與網頁版情報簡報供直接轉發客戶或群組。",
        digest_md_path=str(md_path.resolve()),
        digest_html_path=str(html_path.resolve()),
    )
