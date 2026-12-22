"""Digest formatter & push notifier (Webhook / SMTP Email + local digest archive fallback)."""

from __future__ import annotations

import json
import smtplib
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment

from core.paths import get_exports_dir
from core.sanitize import is_safe_http_url

_JINJA_ENV = Environment(autoescape=True)

DIGEST_HTML_TPL = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"/><title>{{ title }}</title>
<style>
  body { font-family: "Microsoft JhengHei", sans-serif; color: #0f172a; max-width: 880px; margin: 24px auto; padding: 0 18px; line-height: 1.65; }
  .banner { background: linear-gradient(135deg, #eff6ff, #ecfdf5); border: 1px solid #bfdbfe; border-radius: 10px; padding: 18px 20px; margin-bottom: 18px; }
  h1 { margin: 0 0 6px 0; font-size: 20px; color: #1e3a8a; }
  .summary { background: #f8fafc; border-left: 4px solid #2563eb; padding: 12px 14px; white-space: pre-wrap; margin: 14px 0; }
  .item { border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 14px; margin-bottom: 10px; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; font-weight: 700; margin-right: 6px; }
  .b-tender { background: #fef3c7; color: #92400e; }
  .b-video { background: #ede9fe; color: #5b21b6; }
  .b-news { background: #e0f2fe; color: #075985; }
  .meta { color: #64748b; font-size: 12px; margin-top: 4px; }
</style></head><body>
  <div class="banner">
    <h1>{{ title }}</h1>
    <div>產生時間：{{ generated_at }} ｜ 監控關鍵詞：{{ keywords }} ｜ 共精選 {{ items|length }} 則</div>
  </div>
  <div class="summary">{{ summary }}</div>
  {% for it in items %}
  <div class="item">
    <span class="badge {% if it.item_type == '公開標書' %}b-tender{% elif it.item_type == '行業視頻' %}b-video{% else %}b-news{% endif %}">{{ it.item_type or it.channel }}</span>
    <strong>{{ it.title }}</strong>
    <div class="meta">日期：{{ it.date }} ｜ 來源：{{ it.source }} ｜ 業務相關度：{{ it.relevance_score or 0 }}分{% if it.deadline %} ｜ 截標提醒：{{ it.deadline }}{% endif %}{% if it.recommended_action %} ｜ {{ it.recommended_action }}{% endif %}</div>
    <p style="margin:6px 0 4px 0;">{{ it.snippet }}</p>
    {% if it.url and (it.url.startswith('http://') or it.url.startswith('https://')) %}<a href="{{ it.url }}" target="_blank" rel="noopener noreferrer">開啟原文連結 →</a>{% endif %}
  </div>
  {% endfor %}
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
    """Generate Markdown + HTML digest briefing files and plain-text push body."""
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

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    kw_str = "、".join(str(k) for k in keywords) or "全部"
    top_items = [r for r in (records or []) if isinstance(r, dict)][:15]

    md_lines = [
        f"# {title}",
        f"- 產生時間：{now_str}",
        f"- 監控關鍵詞：{kw_str}",
        f"- 精選筆數：{len(top_items)} 則",
        "",
        "## 重點摘要",
        summary,
        "",
        "## 精選標書、新聞與視頻清單",
    ]
    for idx, it in enumerate(top_items, start=1):
        tag = it.get("item_type") or it.get("channel") or "資訊"
        score = it.get("relevance_score", 0)
        dl = f"｜截標：{it['deadline']}" if it.get("deadline") else ""
        url = it.get("url", "")
        md_lines.append(
            f"{idx}. **[{tag}｜相關度 {score}分{dl}]** {it.get('title', '')}（{it.get('source', '')} / {it.get('date', '')}）"
        )
        if url:
            md_lines.append(f"   - 連結：{url}")

    md_text = "\n".join(md_lines) + "\n"
    md_path.write_text(md_text, encoding="utf-8")

    html_text = _JINJA_ENV.from_string(DIGEST_HTML_TPL).render(
        title=title,
        generated_at=now_str,
        keywords=kw_str,
        summary=summary,
        items=top_items,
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
