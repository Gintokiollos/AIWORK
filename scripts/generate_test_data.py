"""Reproducible test data generator for all 6 modules of Company AI Workbench."""

from __future__ import annotations

import csv
import json
import random
import shutil
import sys
from pathlib import Path

from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.paths import get_test_data_dir


def _write_minimal_pdf(path: Path, lines: list[str]) -> None:
    """Write a valid single-page PDF 1.4 document readable by pypdf without external binaries."""
    escaped = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
    text_ops = ["BT", "/F1 12 Tf", "50 750 Td", "16 TL"]
    for idx, ln in enumerate(escaped):
        if idx == 0:
            text_ops.append(f"({ln}) Tj")
        else:
            text_ops.append(f"T* ({ln}) Tj")
    text_ops.append("ET")
    stream_bytes = "\n".join(text_ops).encode("latin-1", errors="replace")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
        + stream_bytes
        + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(out))


def generate_module1_docs(base: Path) -> int:
    d = base / "module1_docs"
    if d.exists():
        shutil.rmtree(d)
    (d / "batch_a").mkdir(parents=True, exist_ok=True)
    (d / "batch_b").mkdir(parents=True, exist_ok=True)

    # 1. Contract (.txt)
    (d / "nda_contract_2026.txt").write_text(
        "保密協議與服務合約\n甲方：澳門綠威能環保節能科技有限公司\n乙方：示範科技股份有限公司\n"
        "雙方就智慧節能專案之技術文件與報價資料負有保密義務，違約金為合約總額 20%。\n"
        "待辦：請法務於 2026-05-01 前完成用印確認。",
        encoding="utf-8",
    )
    # 2. Meeting minutes (.md)
    (d / "weekly_meeting_0415.md").write_text(
        "# 產品開發週會會議紀錄\n\n- 與會人員：王經理、陳工程師、林業務\n"
        "- 討論事項：IAQS 空氣品質監測器韌體 v1.15 驗證進度\n"
        "- 決議：下週三前完成批次校正測試\n- 待辦：請業務部彙整第二季客戶需求。",
        encoding="utf-8",
    )
    # 3. Procurement (.csv)
    (d / "po_sensors_q2.csv").write_text(
        "採購單號,供應商,品項,數量,交期\n"
        "PO-2026-001,台灣感測科技,CO2感測模組,120,2026-05-10\n"
        "PO-2026-002,永鑫電子,工業電源供應器,60,2026-05-15\n",
        encoding="utf-8-sig",
    )
    # 4. Technical spec (.docx)
    doc = Document()
    doc.add_heading("IOT 智能邏輯控制系統 DO16 技術規格書", level=1)
    doc.add_paragraph("本系統支援 16 路數位輸出控制、Modbus TCP 與雲端遠端排程功能。")
    doc.add_paragraph("工作溫度：-10°C 至 60°C，通訊介面：RS485 / Ethernet。")
    doc.save(str(d / "tech_spec_do16.docx"))

    # 5. Quote summary (.docx)
    qdoc = Document()
    qdoc.add_heading("2026 Q2 專案報價單草稿", level=1)
    qdoc.add_paragraph("報價單號 QT-20260401，包含 IAQS 監測器單價 12,800 與安裝稅額說明。")
    qdoc.save(str(d / "quotation_draft_q2.docx"))

    # 6. Technical PDF (.pdf)
    _write_minimal_pdf(
        d / "iot_cloudbox_manual.pdf",
        [
            "IOT Cloud Box Technical Manual v1.47",
            "System Architecture: Edge Gateway + Modbus RTU + HTTPS Upload",
            "Hardware Spec: 24V DC Power, Dual RS485, Web Dashboard",
            "Action TODO: Verify firmware checksum before deployment.",
        ],
    )
    # 7. Procurement PDF (.pdf)
    _write_minimal_pdf(
        d / "supplier_purchase_order.pdf",
        [
            "Purchase Order PO-2026-088",
            "Supplier: GreenPower Components Ltd",
            "Item: IAQS Enclosure Kit Qty 50 Delivery 2026-06-01",
        ],
    )
    # 8 & 9. Deliberate duplicate filename conflict in two subfolders
    (d / "batch_a" / "採購申請單.txt").write_text(
        "採購申請單（A部門）\n供應商：光華電子\n申請品項：溫濕度探頭 30 組，交期 2026-05-20。",
        encoding="utf-8",
    )
    (d / "batch_b" / "採購申請單.txt").write_text(
        "採購申請單（B部門）\n供應商：宏達工業\n申請品項：導軌式電錶 15 台，交期 2026-05-25。",
        encoding="utf-8",
    )
    # 10. Real Excel (.xlsx) quotation for 碳中和有限公司
    wb = Workbook()
    ws = wb.active
    ws.title = "報價明細"
    ws.append(["報價單", "單號：QT-2026-0520", "日期：2026-05-20"])
    ws.append(["客戶名稱：", "碳中和有限公司", ""])
    ws.append(["品名", "數量", "單價"])
    ws.append(["ESG 空調控制器", 8, 1200])
    ws.append(["雲端記錄傳輸系統", 1, 7500])
    wb.save(str(d / "excel_quote_carbon.xlsx"))

    # 11. Unidentifiable company note (must go to 未分類公司_待確認)
    (d / "random_memo_no_company.txt").write_text(
        "臨時備忘錄\n明天下午三點記得檢查會議室冷氣濾網與投影機遙控器電池。",
        encoding="utf-8",
    )

    # 12. Deliberate empty / abnormal file
    (d / "empty_abnormal_file.txt").write_text("", encoding="utf-8")

    return 12


def generate_module2_kb(base: Path) -> int:
    d = base / "module2_kb"
    if d.exists():
        shutil.rmtree(d)
    for role in ("public", "hr", "finance"):
        (d / role).mkdir(parents=True, exist_ok=True)

    (d / "public" / "company_handbook.md").write_text(
        "# 企業員工手冊（公開版）\n\n"
        "## 辦公時間與請假\n本公司標準上班時間為週一至週五 09:00 至 18:00，午休一小時。\n\n"
        "## 產品保固政策\n所有 IAQS 空氣品質監測器與 DO16 控制器均提供 24 個月原廠硬體保固，保固期內非人為損壞免費維修。\n\n"
        "## 客服專線\n技術支援信箱為 support@greenvision-demo.local，回應 SLA 為 4 小時內。",
        encoding="utf-8",
    )
    (d / "hr" / "hr_benefits_policy.txt").write_text(
        "人資內部福利辦法（限人資與管理層）\n\n"
        "年度健康檢查補助標準：正職員工滿一年每人每年補助新台幣 6,500 元，須檢附合格醫院收據核銷。\n\n"
        "員工推薦獎金：成功推薦資深演算法工程師並通過試用期者，核發推薦獎金 30,000 元。",
        encoding="utf-8",
    )
    (d / "finance" / "finance_reimbursement.txt").write_text(
        "財務報銷與預算審批規範（限財務與管理層）\n\n"
        "國內出差住宿費上限：台北與澳門地區每晚最高報銷 3,800 元，其他地區每晚 2,800 元。\n\n"
        "採購核決權限：單筆採購金額超過 150,000 元須經財務長與總經理雙簽核准，付款條件預設為月結 45 天。",
        encoding="utf-8",
    )

    qa_cases = {
        "answerable_public": {
            "role": "public",
            "question": "請問 IAQS 空氣品質監測器與 DO16 控制器的原廠保固期是多久？",
            "expected_source": "company_handbook.md",
            "expected_keyword": "24 個月",
        },
        "answerable_hr": {
            "role": "hr",
            "question": "請問公司員工年度健檢補助標準是多少？",
            "expected_source": "hr_benefits_policy.txt",
            "expected_keyword": "6,500",
        },
        "rbac_blocked_finance_by_public": {
            "role": "public",
            "question": "請問單筆採購金額超過多少須經財務長雙簽核准？付款條件是月結幾天？",
            "forbidden_source": "finance_reimbursement.txt",
        },
        "unmentioned_must_refuse": {
            "role": "admin",
            "question": "請問公司火星殖民地太空梭停車場的收費費率是多少？",
            "expect_refusal": True,
        },
    }
    (d / "qa_cases.json").write_text(
        json.dumps(qa_cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 3


def generate_module3_reports(base: Path) -> dict:
    d = base / "module3_reports"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)

    rng = random.Random(20261219)
    regions = ["台北", "澳門", "台中", "高雄", "香港"]
    product_lines = ["IAQS監測器", "DO16控制器", "Cloud Box閘道", "SP節能系統"]
    sources = ["sales", "support", "log"]
    notes_pool = [
        "IAQS 空氣品質監測器安裝完成，節能效益明顯",
        "DO16 邏輯控制模組通訊延遲排查紀錄",
        "Cloud Box 數據上傳正常，客戶續約採購",
        "SP節能系統空調最佳化專案驗收",
        "IAQS 感測器定期校正與維護通知",
        "SKYNET 藍芽感測器訊號測試日誌",
    ]

    rows = []
    for i in range(1, 141):
        month = rng.randint(1, 6)
        day = rng.randint(1, 28)
        date_str = f"2026-{month:02d}-{day:02d}"
        region = rng.choice(regions)
        pline = rng.choice(product_lines)
        src = rng.choice(sources)
        note = rng.choice(notes_pool)
        amount = round(rng.uniform(3500.0, 48000.0), 2)

        # Deliberately inject missing values in specific deterministic indices
        if i in (7, 23, 55, 88):
            region = ""
        if i in (12, 44, 99):
            amount = ""

        rows.append(
            {
                "record_id": f"REC-{i:04d}",
                "date": date_str,
                "region": region,
                "product_line": pline,
                "source_type": src,
                "amount": amount,
                "description": note,
            }
        )

    # Deliberately inject 8 exact duplicate rows
    dup_indices = [0, 5, 10, 15, 20, 25, 30, 35]
    for idx in dup_indices:
        rows.append(dict(rows[idx]))

    csv_path = d / "business_records.csv"
    fieldnames = ["record_id", "date", "region", "product_line", "source_type", "amount", "description"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    # Compute exact deterministic expected_stats.json for verification
    dedup_rows = rows[:140]

    def _calc_expected(kws: list[str], start: str = "", end: str = "", src_f: str = "") -> dict:
        matched = []
        for r in dedup_rows:
            if src_f and r["source_type"] != src_f:
                continue
            if start and r["date"] < start:
                continue
            if end and r["date"] > end:
                continue
            blob = " ".join(str(v) for v in r.values()).lower()
            if not kws or any(k.lower() in blob for k in kws):
                matched.append(r)
        nums = [float(r["amount"]) for r in matched if r["amount"] != ""]
        return {
            "total_raw_rows": len(rows),
            "duplicate_rows": len(dup_indices),
            "matched_rows": len(matched),
            "amount_sum": round(sum(nums), 2),
            "missing_amount_in_matched": sum(1 for r in matched if r["amount"] == ""),
            "missing_region_in_matched": sum(1 for r in matched if r["region"] == ""),
        }

    expected = {
        "scenario_iaqs_all": _calc_expected(["IAQS"]),
        "scenario_zh_en_q1": _calc_expected(["IAQS", "節能"], start="2026-01-01", end="2026-03-31"),
        "scenario_sales_only": _calc_expected(["Cloud Box"], src_f="sales"),
    }
    (d / "expected_stats.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return expected


def generate_module4_quotes(base: Path) -> int:
    d = base / "module4_quotes"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)

    products = [
        {
            "sku": "IAQS-100",
            "name": "多合一室內空氣品質監測器",
            "category": "環境監測",
            "unit": "台",
            "unit_price": 12800.0,
            "max_discount": 0.15,
            "tax_rate": 0.05,
            "status": "active",
            "specs": "CO2/PM2.5/TVOC/溫濕度 RS485",
            "aliases": "IAQS|空氣品質監測器|室內空氣品質監測器",
        },
        {
            "sku": "IAQS-100-PRO",
            "name": "多合一室內空氣品質監測器 Pro",
            "category": "環境監測",
            "unit": "台",
            "unit_price": 16800.0,
            "max_discount": 0.12,
            "tax_rate": 0.05,
            "status": "active",
            "specs": "含甲醛與Wi-Fi/LoRa雙模組",
            "aliases": "IAQS Pro|空氣品質監測器Pro",
        },
        {
            "sku": "DO16-200",
            "name": "IOT智能邏輯控制系統 DO16",
            "category": "邏輯控制",
            "unit": "台",
            "unit_price": 24500.0,
            "max_discount": 0.10,
            "tax_rate": 0.05,
            "status": "active",
            "specs": "16路數位輸出 Modbus TCP",
            "aliases": "DO16|IOT智能邏輯控制系統|邏輯控制系統",
        },
        {
            "sku": "CLDBOX-300",
            "name": "網頁型智能記錄傳輸系統 Cloud Box",
            "category": "數據閘道",
            "unit": "套",
            "unit_price": 18000.0,
            "max_discount": 0.20,
            "tax_rate": 0.00,
            "status": "active",
            "specs": "零稅率外銷軟體整合授權",
            "aliases": "Cloud Box|智能記錄傳輸系統",
        },
        {
            "sku": "SKYNET-OLD",
            "name": "藍芽感測接收系統一代機",
            "category": "無線感測",
            "unit": "台",
            "unit_price": 9500.0,
            "max_discount": 0.10,
            "tax_rate": 0.05,
            "status": "discontinued",
            "specs": "已停售舊款",
            "aliases": "SKYNET一代|舊款藍芽接收器",
        },
    ]

    csv_path = d / "products.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(products[0].keys()))
        writer.writeheader()
        writer.writerows(products)

    quote_cases = {
        "normal_case": {
            "customer_name": "宏泰建築管理股份有限公司",
            "items": [
                {"sku_or_name": "IAQS-100", "qty": 3, "discount_rate": 0.10},
                {"sku_or_name": "CLDBOX-300", "qty": 2, "discount_rate": 0.05},
            ],
            # IAQS-100: gross=38400, disc=3840, net=34560, tax(5%)=1728, total=36288
            # CLDBOX-300: gross=36000, disc=1800, net=34200, tax(0%)=0, total=34200
            "expected": {
                "subtotal": 74400.0,
                "discount_total": 5640.0,
                "net_total": 68760.0,
                "tax_total": 1728.0,
                "grand_total": 70488.0,
            },
        },
        "edge_cases": {
            "customer_name": "邊界測試客戶",
            "items": [
                {"sku_or_name": "不存在的神秘儀器", "qty": 2, "discount_rate": 0.0},
                {"sku_or_name": "DO16-200", "qty": 1, "discount_rate": 0.25},  # exceeds 10% max_discount
                {"sku_or_name": "SKYNET-OLD", "qty": 1, "discount_rate": 0.0},  # discontinued
                {"sku_or_name": "IAQS-100", "qty": -2, "discount_rate": 0.0},  # invalid negative qty
            ],
        },
    }
    (d / "quote_cases.json").write_text(
        json.dumps(quote_cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return len(products)


def generate_module5_images(base: Path) -> int:
    d = base / "module5_images"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)

    def _make_panel(
        filename: str,
        red_ur: bool = False,
        red_bl: bool = False,
        blue_sq: bool = False,
        dual_holes: bool = False,
    ) -> None:
        img = Image.new("RGB", (320, 240), (232, 236, 240))
        draw = ImageDraw.Draw(img)
        # Base industrial panel chassis
        draw.rectangle([16, 16, 304, 224], outline=(70, 80, 95), width=3, fill=(215, 220, 226))
        draw.rectangle([32, 40, 150, 120], outline=(90, 100, 115), width=2, fill=(190, 200, 210))
        if red_ur:
            # Target structure: Upper-right red circular connector
            draw.ellipse([238, 28, 286, 76], fill=(220, 38, 38), outline=(140, 20, 20), width=3)
            draw.ellipse([254, 44, 270, 60], fill=(245, 210, 210))
        if red_bl:
            # Distractor: Red circle in bottom-left
            draw.ellipse([36, 160, 84, 208], fill=(220, 38, 38), outline=(140, 20, 20), width=3)
        if blue_sq:
            # Distractor: Blue square in upper-right
            draw.rectangle([238, 30, 286, 78], fill=(37, 99, 235), outline=(29, 78, 216), width=2)
        if dual_holes:
            draw.ellipse([180, 160, 208, 188], fill=(20, 20, 20))
            draw.ellipse([226, 160, 254, 188], fill=(20, 20, 20))
        img.save(d / filename)

    # Reference image
    _make_panel("reference_target.png", red_ur=True)

    ground_truth = []
    specs = [
        ("panel_01_hit.png", True, False, False, False, True, "右上角含紅色圓形接頭"),
        ("panel_02_hit.png", True, False, False, True, True, "右上角含紅色圓形接頭＋雙孔"),
        ("panel_03_hit.png", True, False, False, False, True, "右上角含紅色圓形接頭"),
        ("panel_04_hit.png", True, False, False, True, True, "右上角含紅色圓形接頭＋雙孔"),
        ("panel_05_hit.png", True, False, False, False, True, "右上角含紅色圓形接頭"),
        ("panel_06_miss_blank.png", False, False, False, False, False, "無目標結構（標準空白面板）"),
        ("panel_07_miss_blue.png", False, False, True, False, False, "右上角為藍色方塊干擾物"),
        ("panel_08_miss_blue2.png", False, False, True, True, False, "右上角為藍色方塊＋雙孔"),
        ("panel_09_miss_holes.png", False, False, False, True, False, "僅含底部雙平行開孔"),
        ("panel_10_distract_bl.png", False, True, False, False, False, "紅色圓形位於左下角（位置不符）"),
        ("panel_11_distract_bl2.png", False, True, True, False, False, "左下角紅圓＋右上藍方塊"),
        ("panel_12_miss_clean.png", False, False, False, False, False, "無任何接頭特徵"),
    ]
    for fname, r_ur, r_bl, b_sq, d_h, expected, desc in specs:
        _make_panel(fname, red_ur=r_ur, red_bl=r_bl, blue_sq=b_sq, dual_holes=d_h)
        ground_truth.append(
            {"filename": fname, "expected_matched": "true" if expected else "false", "note": desc}
        )

    gt_path = d / "image_ground_truth.csv"
    with gt_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["filename", "expected_matched", "note"])
        writer.writeheader()
        writer.writerows(ground_truth)
    return len(specs)


def generate_module6_video(base: Path) -> int:
    d = base / "module6_video"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)

    (d / "product_brief.txt").write_text(
        "產品名稱：多合一室內空氣品質監測器（IAQS v1.14）\n"
        "核心亮點：整合 CO2、PM2.5、TVOC、溫濕度監測，支援 RS485 與雲端即時看板，"
        "可連動空調與新風系統實現智慧節能，廣泛應用於商辦大樓、學校與醫院。",
        encoding="utf-8",
    )
    params = {
        "topic": "IAQS 多合一室內空氣品質監測器智慧節能方案",
        "audience": "商辦物業管理主管與機電工程師",
        "total_duration": 30,
        "style": "專業商務科技風",
    }
    (d / "video_params.json").write_text(
        json.dumps(params, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 2


def generate_all() -> dict:
    base = get_test_data_dir()
    summary = {
        "module1_docs": generate_module1_docs(base),
        "module2_kb": generate_module2_kb(base),
        "module3_reports": generate_module3_reports(base),
        "module4_quotes": generate_module4_quotes(base),
        "module5_images": generate_module5_images(base),
        "module6_video": generate_module6_video(base),
    }
    return summary


if __name__ == "__main__":
    res = generate_all()
    print("測試資料生成完成：", json.dumps(res, ensure_ascii=False, indent=2))
