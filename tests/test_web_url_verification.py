"""Unit tests for concurrent tender/news URL liveness verification & broken-link filtering."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from core.web_search_adapter import WebSearchAdapter, WebSearchItem


def test_filter_live_items_drops_404_500_soft404_and_keeps_200_redirect_waf() -> None:
    class _Handler(BaseHTTPRequestHandler):
        def do_HEAD(self):
            if self.path == "/ok":
                self.send_response(200)
                self.end_headers()
            elif self.path == "/redir":
                self.send_response(302)
                self.send_header("Location", "/ok")
                self.end_headers()
            elif self.path == "/waf":
                self.send_response(403)
                self.end_headers()
            elif self.path == "/dead404":
                self.send_response(404)
                self.end_headers()
            elif self.path == "/err500":
                self.send_response(500)
                self.end_headers()
            elif self.path == "/soft404":
                self.send_response(405)  # force GET fallback
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self):
            if self.path == "/soft404":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<html><head><title>404 找不到網頁</title></head><body>Oops</body></html>".encode("utf-8"))
            else:
                self.do_HEAD()

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        adapter = WebSearchAdapter(verify_urls=True)
        items = [
            WebSearchItem("正常標書", "DSOP", "2026-12-29", "ok", f"{base}/ok", "公開標書"),
            WebSearchItem("跳轉標書", "IAM", "2026-12-29", "redir", f"{base}/redir", "公開標書"),
            WebSearchItem("WAF保護網站", "GCS", "2026-12-29", "waf", f"{base}/waf", "新聞動態"),
            WebSearchItem("過期404標書", "DSOP", "2026-12-29", "dead", f"{base}/dead404", "公開標書"),
            WebSearchItem("伺服器500錯誤", "IAM", "2026-12-29", "err", f"{base}/err500", "公開標書"),
            WebSearchItem("假200軟404", "BO", "2026-12-29", "soft", f"{base}/soft404", "公開標書"),
        ]
        alive, dropped = adapter.filter_live_items(items)
        assert dropped == 3
        titles = [x.title for x in alive]
        assert titles == ["正常標書", "跳轉標書", "WAF保護網站"]
        # Redirected item should be resolved to its live canonical target
        assert alive[1].url == f"{base}/ok"
    finally:
        srv.shutdown()
        srv.server_close()


def test_filter_live_items_blocks_google_sorry_and_gnews_wrappers_without_probing() -> None:
    import base64
    from core.web_search_adapter import _is_google_wrapper_or_sorry, _try_decode_gnews_url_offline

    adapter = WebSearchAdapter(verify_urls=True)
    items = [
        WebSearchItem("Google封鎖頁", "Google", "2026-12-30", "", "https://www.google.com/sorry/index?continue=abc", "新聞動態"),
        WebSearchItem("未解開GNews包裝", "GNews", "2026-12-30", "", "https://news.google.com/rss/articles/AU_yqL_opaque_token", "公開標書"),
    ]
    alive, dropped = adapter.filter_live_items(items)
    assert alive == []
    assert dropped == 2
    assert _is_google_wrapper_or_sorry("https://news.google.com/rss/articles/xyz") is True
    assert _is_google_wrapper_or_sorry("https://www.dsop.gov.mo/tender/1") is False

    # Legacy CBMi base64 Google News token decodes offline to direct publisher URL (\x08\x13\x22 encodes as 'CBMi')
    raw_token = b"\x08\x13\x22\x1ehttps://www.dsop.gov.mo/tender"
    tok = base64.urlsafe_b64encode(raw_token).decode("ascii").rstrip("=")
    assert tok.startswith("CBMi")
    decoded = _try_decode_gnews_url_offline(f"https://news.google.com/rss/articles/{tok}")
    assert decoded == "https://www.dsop.gov.mo/tender"


def test_target_sites_strict_domain_filter_and_ddg_unwrap() -> None:
    from core.web_search_adapter import _matches_target_sites, _unwrap_ddg_url

    macau_sites = ["dsop.gov.mo", "iam.gov.mo", "dsscu.gov.mo", "bo.io.gov.mo", "gcs.gov.mo"]
    assert _matches_target_sites("https://www.dsop.gov.mo/tender/2026", macau_sites) is True
    assert _matches_target_sites("https://bo.io.gov.mo/bo/ii/2026/01/", macau_sites) is True
    assert _matches_target_sites("https://www.gov.mo/zh-hant/news/1290210/", macau_sites) is True
    # Unrelated Microsoft/forum noise MUST be rejected when target_sites are set
    assert _matches_target_sites("https://support.microsoft.com/en-us/windows", macau_sites) is False
    assert _matches_target_sites("https://www.elevenforum.com/t/123", macau_sites) is False

    ddg_href = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.dsop.gov.mo%2Fpublic%2Ftraf&rut=abc"
    assert _unwrap_ddg_url(ddg_href) == "https://www.dsop.gov.mo/public/traf"
