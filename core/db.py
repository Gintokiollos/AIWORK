"""SQLite database initialization and CRUD operations for Company AI Workbench."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.paths import get_db_path
from core.sanitize import safe_float
from core.secret_store import decrypt_secret, encrypt_secret, is_encrypted_secret


def tokenize_for_fts(text: str) -> str:
    """Insert spaces between CJK characters so SQLite FTS5 unicode61 indexes Chinese cleanly."""
    if not text:
        return ""
    # Separate CJK Unified Ideographs so both single-char and phrase queries match
    spaced = re.sub(r"([\u4e00-\u9fff])", r" \1 ", text)
    return re.sub(r"\s+", " ", spaced).strip()


class WorkbenchDB:
    """Thread-safe lightweight SQLite wrapper for products, quotes, KB, and task logs."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
            except sqlite3.OperationalError:
                pass
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS products (
                    sku TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT DEFAULT '',
                    unit TEXT DEFAULT '台',
                    unit_price REAL NOT NULL,
                    max_discount REAL DEFAULT 0.15,
                    tax_rate REAL DEFAULT 0.05,
                    status TEXT DEFAULT 'active',
                    specs TEXT DEFAULT '',
                    aliases TEXT DEFAULT '',
                    currency TEXT DEFAULT '',
                    cost_price REAL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS quotes (
                    quote_no TEXT PRIMARY KEY,
                    customer_name TEXT DEFAULT '',
                    status TEXT DEFAULT '報價草稿－待審核',
                    subtotal REAL DEFAULT 0,
                    discount_total REAL DEFAULT 0,
                    tax_total REAL DEFAULT 0,
                    grand_total REAL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    valid_until TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    export_path TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS kb_documents (
                    doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filename TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    access_role TEXT NOT NULL DEFAULT 'public',
                    indexed_at TEXT NOT NULL,
                    chunk_count INTEGER DEFAULT 0,
                    is_demo INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS kb_chunks (
                    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    filename TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    page_or_section TEXT DEFAULT '',
                    access_role TEXT NOT NULL DEFAULT 'public',
                    content TEXT NOT NULL,
                    searchable_text TEXT NOT NULL,
                    embedding_json TEXT DEFAULT '',
                    FOREIGN KEY (doc_id) REFERENCES kb_documents(doc_id) ON DELETE CASCADE
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunks_fts USING fts5(
                    searchable_text,
                    filename,
                    access_role,
                    content='kb_chunks',
                    content_rowid='chunk_id'
                );

                CREATE TRIGGER IF NOT EXISTS kb_chunks_ai AFTER INSERT ON kb_chunks BEGIN
                    INSERT INTO kb_chunks_fts(rowid, searchable_text, filename, access_role)
                    VALUES (new.chunk_id, new.searchable_text, new.filename, new.access_role);
                END;

                CREATE TRIGGER IF NOT EXISTS kb_chunks_ad AFTER DELETE ON kb_chunks BEGIN
                    INSERT INTO kb_chunks_fts(kb_chunks_fts, rowid, searchable_text, filename, access_role)
                    VALUES ('delete', old.chunk_id, old.searchable_text, old.filename, old.access_role);
                END;

                CREATE TABLE IF NOT EXISTS task_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    module TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    output_path TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hr_employees (
                    emp_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    department TEXT DEFAULT '工程部',
                    position TEXT DEFAULT '',
                    employment_type TEXT DEFAULT '全職',
                    base_salary REAL DEFAULT 0,
                    currency TEXT DEFAULT 'MOP',
                    hire_date TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    status TEXT DEFAULT '在職',
                    safety_card_expiry TEXT DEFAULT '',
                    blue_card_expiry TEXT DEFAULT '',
                    special_cert_name TEXT DEFAULT '',
                    special_cert_expiry TEXT DEFAULT '',
                    notes TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS hr_leaves (
                    leave_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    emp_id TEXT NOT NULL,
                    emp_name TEXT NOT NULL,
                    leave_type TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    days REAL DEFAULT 1.0,
                    reason TEXT DEFAULT '',
                    status TEXT DEFAULT '待審批',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hr_candidates (
                    cand_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_title TEXT NOT NULL,
                    name TEXT NOT NULL,
                    source_file TEXT DEFAULT '',
                    score REAL DEFAULT 0,
                    highlights TEXT DEFAULT '',
                    risks TEXT DEFAULT '',
                    status TEXT DEFAULT '待篩選',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS field_dispatches (
                    task_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_date TEXT NOT NULL,
                    time_slot TEXT DEFAULT '09:00-12:00',
                    site_name TEXT NOT NULL,
                    site_address TEXT DEFAULT '',
                    service_item TEXT DEFAULT '日常清潔',
                    assignee_name TEXT NOT NULL,
                    status TEXT DEFAULT '待出發',
                    checkin_time TEXT DEFAULT '',
                    checkin_photo TEXT DEFAULT '',
                    checkout_time TEXT DEFAULT '',
                    checkout_photo TEXT DEFAULT '',
                    gps_note TEXT DEFAULT '',
                    supervisor_note TEXT DEFAULT '',
                    sync_state TEXT DEFAULT '本機儲存',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cctv_cameras (
                    cam_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    ip_address TEXT NOT NULL,
                    port INTEGER DEFAULT 554,
                    stream_url TEXT NOT NULL UNIQUE,
                    username TEXT DEFAULT '',
                    password TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    protocol TEXT DEFAULT 'RTSP',
                    enabled INTEGER DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inventory_items (
                    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    category TEXT DEFAULT '清潔耗材',
                    quantity REAL DEFAULT 0,
                    unit TEXT DEFAULT '個',
                    min_stock REAL DEFAULT 5,
                    location TEXT DEFAULT '總倉',
                    last_note TEXT DEFAULT '',
                    photo_paths TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inventory_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER,
                    item_name TEXT NOT NULL,
                    action TEXT NOT NULL,
                    delta REAL NOT NULL,
                    after_qty REAL NOT NULL,
                    note TEXT DEFAULT '',
                    photo_paths TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workspace_memory (
                    mem_key TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_habits (
                    habit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    domain TEXT NOT NULL DEFAULT 'general',
                    habit_key TEXT NOT NULL UNIQUE,
                    instruction TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'auto',
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                """
            )
            # Safe schema migration for existing DBs missing newer columns
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(kb_documents)").fetchall()]
            if "is_demo" not in cols:
                conn.execute("ALTER TABLE kb_documents ADD COLUMN is_demo INTEGER DEFAULT 0")
            p_cols = [r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()]
            if "currency" not in p_cols:
                conn.execute("ALTER TABLE products ADD COLUMN currency TEXT DEFAULT ''")
            if "cost_price" not in p_cols:
                conn.execute("ALTER TABLE products ADD COLUMN cost_price REAL DEFAULT 0")
            inv_cols = [r["name"] for r in conn.execute("PRAGMA table_info(inventory_items)").fetchall()]
            if "photo_paths" not in inv_cols:
                conn.execute("ALTER TABLE inventory_items ADD COLUMN photo_paths TEXT DEFAULT ''")
            inv_log_cols = [r["name"] for r in conn.execute("PRAGMA table_info(inventory_logs)").fetchall()]
            if "photo_paths" not in inv_log_cols:
                conn.execute("ALTER TABLE inventory_logs ADD COLUMN photo_paths TEXT DEFAULT ''")

    # ---- Products ----
    def upsert_products(self, products: Iterable[Dict[str, Any]]) -> int:
        count = 0
        with self.connect() as conn:
            for p in products:
                conn.execute(
                    """
                    INSERT INTO products (
                        sku, name, category, unit, unit_price, max_discount,
                        tax_rate, status, specs, aliases, currency, cost_price
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(sku) DO UPDATE SET
                        name=excluded.name,
                        category=excluded.category,
                        unit=excluded.unit,
                        unit_price=excluded.unit_price,
                        max_discount=excluded.max_discount,
                        tax_rate=excluded.tax_rate,
                        status=excluded.status,
                        specs=excluded.specs,
                        aliases=excluded.aliases,
                        currency=excluded.currency,
                        cost_price=excluded.cost_price
                    """,
                    (
                        str(p["sku"]).strip(),
                        str(p["name"]).strip(),
                        str(p.get("category", "")).strip(),
                        str(p.get("unit", "台")).strip() or "台",
                        safe_float(p.get("unit_price"), default=0.0, min_val=0.0),
                        safe_float(p.get("max_discount", 0.15), default=0.15, min_val=0.0, max_val=1.0),
                        safe_float(p.get("tax_rate", 0.05), default=0.05, min_val=0.0, max_val=1.0),
                        str(p.get("status", "active")).strip() or "active",
                        str(p.get("specs", "")).strip(),
                        str(p.get("aliases", "")).strip(),
                        str(p.get("currency", "")).strip(),
                        safe_float(p.get("cost_price", 0.0), default=0.0, min_val=0.0),
                    ),
                )
                count += 1
        return count

    def list_products(self, include_inactive: bool = True) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if include_inactive:
                rows = conn.execute("SELECT * FROM products ORDER BY sku").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM products WHERE status = 'active' ORDER BY sku"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_product(self, sku: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
            return dict(row) if row else None

    def clear_products(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM products")

    # ---- Quotes ----
    def save_quote(self, quote: Dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO quotes (
                    quote_no, customer_name, status, subtotal, discount_total,
                    tax_total, grand_total, created_at, valid_until, items_json, export_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(quote_no) DO UPDATE SET
                    customer_name=excluded.customer_name,
                    status=excluded.status,
                    subtotal=excluded.subtotal,
                    discount_total=excluded.discount_total,
                    tax_total=excluded.tax_total,
                    grand_total=excluded.grand_total,
                    valid_until=excluded.valid_until,
                    items_json=excluded.items_json,
                    export_path=excluded.export_path
                """,
                (
                    quote["quote_no"],
                    quote.get("customer_name", ""),
                    quote.get("status", "報價草稿－待審核"),
                    safe_float(quote.get("subtotal", 0), default=0.0),
                    safe_float(quote.get("discount_total", 0), default=0.0),
                    safe_float(quote.get("tax_total", 0), default=0.0),
                    safe_float(quote.get("grand_total", 0), default=0.0),
                    quote.get("created_at", datetime.now().isoformat(timespec="seconds")),
                    quote.get("valid_until", ""),
                    json.dumps(quote.get("items", []), ensure_ascii=False),
                    quote.get("export_path", ""),
                ),
            )

    def list_quotes(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM quotes ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                try:
                    d["items"] = json.loads(d.get("items_json", "[]"))
                except json.JSONDecodeError:
                    d["items"] = []
                result.append(d)
            return result

    # ---- Knowledge Base ----
    def clear_kb(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM kb_chunks")
            conn.execute("DELETE FROM kb_documents")

    def delete_kb_document_by_path(self, source_path: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM kb_documents WHERE source_path = ?", (source_path,))

    def delete_kb_document(self, doc_id: int) -> int:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM kb_documents WHERE doc_id = ?", (int(doc_id),))
            return int(cur.rowcount)

    def delete_demo_kb_documents(self) -> int:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM kb_documents WHERE is_demo = 1")
            return int(cur.rowcount)

    def add_kb_document(
        self,
        filename: str,
        source_path: str,
        access_role: str,
        chunks: List[Dict[str, Any]],
        is_demo: bool = False,
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            # Replace existing entry for same source_path
            conn.execute("DELETE FROM kb_documents WHERE source_path = ?", (source_path,))
            cur = conn.execute(
                """
                INSERT INTO kb_documents (filename, source_path, access_role, indexed_at, chunk_count, is_demo)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (filename, source_path, access_role, now, len(chunks), 1 if is_demo else 0),
            )
            doc_id = int(cur.lastrowid)
            for idx, ch in enumerate(chunks, start=1):
                content = str(ch["content"])
                emb = ch.get("embedding")
                conn.execute(
                    """
                    INSERT INTO kb_chunks (
                        doc_id, filename, chunk_index, page_or_section,
                        access_role, content, searchable_text, embedding_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        filename,
                        idx,
                        str(ch.get("page_or_section", f"段落 {idx}")),
                        access_role,
                        content,
                        tokenize_for_fts(f"{filename} {content}"),
                        json.dumps(emb) if emb else "",
                    ),
                )
            return doc_id

    def list_kb_documents(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kb_documents ORDER BY indexed_at DESC, doc_id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_kb_chunks_for_doc(self, doc_id: int) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kb_chunks WHERE doc_id = ? ORDER BY chunk_index ASC, chunk_id ASC",
                (int(doc_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_kb_chunks_by_roles(self, allowed_roles: List[str]) -> List[Dict[str, Any]]:
        if not allowed_roles:
            return []
        placeholders = ",".join("?" for _ in allowed_roles)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM kb_chunks WHERE access_role IN ({placeholders}) ORDER BY chunk_id",
                tuple(allowed_roles),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_kb_chunks_with_embeddings(self, allowed_roles: List[str]) -> List[Dict[str, Any]]:
        if not allowed_roles:
            return []
        placeholders = ",".join("?" for _ in allowed_roles)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM kb_chunks WHERE access_role IN ({placeholders}) AND embedding_json != '' ORDER BY chunk_id",
                tuple(allowed_roles),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_kb_chunks_by_roles(self, allowed_roles: List[str]) -> int:
        if not allowed_roles:
            return 0
        placeholders = ",".join("?" for _ in allowed_roles)
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM kb_chunks WHERE access_role IN ({placeholders})",
                tuple(allowed_roles),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def list_kb_roles(self) -> List[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT DISTINCT access_role FROM kb_documents").fetchall()
            return [str(r["access_role"]) for r in rows if r["access_role"]]

    def fts_search_chunks(
        self, query_terms: List[str], allowed_roles: List[str], limit: int = 20
    ) -> List[Dict[str, Any]]:
        if not query_terms or not allowed_roles:
            return []
        cleaned: List[str] = []
        seen = set()
        for t in query_terms:
            # Replace punctuation (-, ., /, _) with spaces so FTS5 unicode61 matches
            # hyphenated/dotted model codes like DO-16, v1.14.1, PO-2026-9988 cleanly.
            spaced = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", str(t or "")).strip()
            if not spaced:
                continue
            parts = spaced.split()
            expr = f'"{spaced}"' if len(parts) > 1 else f'"{parts[0]}"'
            if expr not in seen:
                seen.add(expr)
                cleaned.append(expr)
            if len(parts) > 1:
                for pt in parts:
                    if len(pt) >= 2 and f'"{pt}"' not in seen:
                        seen.add(f'"{pt}"')
                        cleaned.append(f'"{pt}"')
        if not cleaned:
            return []
        fts_query = " OR ".join(cleaned[:64])
        placeholders = ",".join("?" for _ in allowed_roles)
        sql = f"""
            SELECT c.*, bm25(kb_chunks_fts) AS bm25_score
            FROM kb_chunks_fts f
            JOIN kb_chunks c ON c.chunk_id = f.rowid
            WHERE kb_chunks_fts MATCH ? AND c.access_role IN ({placeholders})
            ORDER BY bm25_score ASC
            LIMIT ?
        """
        with self.connect() as conn:
            rows = conn.execute(sql, (fts_query, *allowed_roles, limit)).fetchall()
            return [dict(r) for r in rows]

    # ---- Task Logs ----
    def log_task(
        self,
        module: str,
        title: str,
        status: str,
        summary: str = "",
        output_path: str = "",
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO task_logs (module, title, status, summary, output_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (module, title, status, summary, output_path, now),
            )
            return int(cur.lastrowid)

    def list_task_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM task_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # ---- HR: Employees, Leaves, Candidates ----
    def upsert_hr_employee(self, emp: Dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO hr_employees (
                    emp_id, name, department, position, employment_type,
                    base_salary, currency, hire_date, phone, status,
                    safety_card_expiry, blue_card_expiry,
                    special_cert_name, special_cert_expiry, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(emp_id) DO UPDATE SET
                    name=excluded.name,
                    department=excluded.department,
                    position=excluded.position,
                    employment_type=excluded.employment_type,
                    base_salary=excluded.base_salary,
                    currency=excluded.currency,
                    hire_date=excluded.hire_date,
                    phone=excluded.phone,
                    status=excluded.status,
                    safety_card_expiry=excluded.safety_card_expiry,
                    blue_card_expiry=excluded.blue_card_expiry,
                    special_cert_name=excluded.special_cert_name,
                    special_cert_expiry=excluded.special_cert_expiry,
                    notes=excluded.notes
                """,
                (
                    str(emp["emp_id"]).strip(),
                    str(emp["name"]).strip(),
                    str(emp.get("department", "工程部")).strip() or "工程部",
                    str(emp.get("position", "")).strip(),
                    str(emp.get("employment_type", "全職")).strip() or "全職",
                    safe_float(emp.get("base_salary", 0.0), default=0.0, min_val=0.0),
                    str(emp.get("currency", "MOP")).strip() or "MOP",
                    str(emp.get("hire_date", "")).strip(),
                    str(emp.get("phone", "")).strip(),
                    str(emp.get("status", "在職")).strip() or "在職",
                    str(emp.get("safety_card_expiry", "")).strip(),
                    str(emp.get("blue_card_expiry", "")).strip(),
                    str(emp.get("special_cert_name", "")).strip(),
                    str(emp.get("special_cert_expiry", "")).strip(),
                    str(emp.get("notes", "")).strip(),
                ),
            )

    def list_hr_employees(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hr_employees ORDER BY status ASC, emp_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_hr_employee(self, emp_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM hr_employees WHERE emp_id = ?", (emp_id,))

    def add_hr_leave(self, leave: Dict[str, Any]) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO hr_leaves (
                    emp_id, emp_name, leave_type, start_date, end_date,
                    days, reason, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(leave["emp_id"]).strip(),
                    str(leave["emp_name"]).strip(),
                    str(leave.get("leave_type", "年假")).strip() or "年假",
                    str(leave["start_date"]).strip(),
                    str(leave["end_date"]).strip(),
                    safe_float(leave.get("days", 1.0), default=1.0, min_val=0.5),
                    str(leave.get("reason", "")).strip(),
                    str(leave.get("status", "待審批")).strip() or "待審批",
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_hr_leaves(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hr_leaves ORDER BY leave_id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def update_hr_leave_status(self, leave_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE hr_leaves SET status = ? WHERE leave_id = ?",
                (status, leave_id),
            )

    def add_hr_candidate(self, cand: Dict[str, Any]) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO hr_candidates (
                    job_title, name, source_file, score, highlights, risks, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(cand.get("job_title", "")).strip(),
                    str(cand.get("name", "")).strip(),
                    str(cand.get("source_file", "")).strip(),
                    safe_float(cand.get("score", 0.0), default=0.0, min_val=0.0, max_val=100.0),
                    str(cand.get("highlights", "")).strip(),
                    str(cand.get("risks", "")).strip(),
                    str(cand.get("status", "待篩選")).strip() or "待篩選",
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_hr_candidates(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hr_candidates ORDER BY score DESC, cand_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_hr_candidate_status(self, cand_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE hr_candidates SET status = ? WHERE cand_id = ?",
                (status, cand_id),
            )

    def count_hr_alerts(self, within_days: int = 30) -> tuple[int, int]:
        """Return (expiring_or_expired_certs_count, pending_leaves_count)."""
        today = datetime.now().date()
        expiring_certs = 0
        for emp in self.list_hr_employees():
            if emp.get("status") == "離職":
                continue
            for field in ("safety_card_expiry", "blue_card_expiry", "special_cert_expiry"):
                raw = str(emp.get(field) or "").strip()
                if not raw:
                    continue
                try:
                    dt = datetime.strptime(raw[:10], "%Y-%m-%d").date()
                    if (dt - today).days <= within_days:
                        expiring_certs += 1
                except ValueError:
                    pass
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM hr_leaves WHERE status = '待審批'"
            ).fetchone()
            pending_leaves = int(row["cnt"]) if row else 0
        return expiring_certs, pending_leaves

    # ---- Field Dispatch & Photo Check-in ----
    def add_field_dispatch(self, task: Dict[str, Any]) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO field_dispatches (
                    task_date, time_slot, site_name, site_address, service_item,
                    assignee_name, status, checkin_time, checkin_photo,
                    checkout_time, checkout_photo, gps_note, supervisor_note,
                    sync_state, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(task.get("task_date", "")).strip(),
                    str(task.get("time_slot", "09:00-12:00")).strip() or "09:00-12:00",
                    str(task.get("site_name", "")).strip(),
                    str(task.get("site_address", "")).strip(),
                    str(task.get("service_item", "日常清潔")).strip() or "日常清潔",
                    str(task.get("assignee_name", "")).strip(),
                    str(task.get("status", "待出發")).strip() or "待出發",
                    str(task.get("checkin_time", "")).strip(),
                    str(task.get("checkin_photo", "")).strip(),
                    str(task.get("checkout_time", "")).strip(),
                    str(task.get("checkout_photo", "")).strip(),
                    str(task.get("gps_note", "")).strip(),
                    str(task.get("supervisor_note", "")).strip(),
                    str(task.get("sync_state", "本機儲存")).strip() or "本機儲存",
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_field_dispatches(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM field_dispatches ORDER BY task_date DESC, task_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_field_dispatch(self, task_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM field_dispatches WHERE task_id = ?", (int(task_id),)
            ).fetchone()
            return dict(row) if row else None

    def update_field_dispatch(self, task_id: int, updates: Dict[str, Any]) -> int:
        allowed = {
            "task_date", "time_slot", "site_name", "site_address", "service_item",
            "assignee_name", "status", "checkin_time", "checkin_photo",
            "checkout_time", "checkout_photo", "gps_note", "supervisor_note", "sync_state",
        }
        pairs = [(k, v) for k, v in updates.items() if k in allowed]
        if not pairs:
            return 0
        set_sql = ", ".join(f"{k} = ?" for k, _ in pairs)
        vals = [v for _, v in pairs] + [task_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE field_dispatches SET {set_sql} WHERE task_id = ?", vals)
            return int(cur.rowcount)

    def delete_field_dispatch(self, task_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM field_dispatches WHERE task_id = ?", (task_id,))

    # ------------------------------------------------------------------
    # Module 9: Local Network CCTV Cameras (Video Wall)
    # ------------------------------------------------------------------
    @staticmethod
    def _strip_url_credentials(url: str) -> tuple[str, str, str]:
        """Strip user:pass@ from rtsp/http URLs so credentials are never stored plaintext in stream_url."""
        from urllib.parse import unquote, urlsplit, urlunsplit

        s = str(url or "").strip()
        if not s.startswith(("rtsp://", "http://", "https://")):
            return s, "", ""
        parts = urlsplit(s)
        if not parts.username and not parts.password:
            return s, "", ""
        raw_host = parts.hostname or ""
        host = f"[{raw_host}]" if ":" in raw_host else raw_host
        netloc = f"{host}:{parts.port}" if parts.port else host
        clean = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        return clean, unquote(parts.username or ""), unquote(parts.password or "")

    def upsert_cctv_camera(self, cam: Dict[str, Any]) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        raw_url = str(cam.get("stream_url", "")).strip()
        if not raw_url:
            raise ValueError("鏡頭串流網址不可為空")
        clean_url, url_user, url_pass = self._strip_url_credentials(raw_url)
        user = str(cam.get("username", "")).strip() or url_user
        raw_pass = str(cam.get("password", "")).strip() or url_pass
        stored_pass = (
            raw_pass
            if (not raw_pass or is_encrypted_secret(raw_pass))
            else encrypt_secret(raw_pass)
        )
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT cam_id FROM cctv_cameras WHERE stream_url = ?", (clean_url,)
            ).fetchone()
            if existing:
                cam_id = int(existing["cam_id"])
                conn.execute(
                    """
                    UPDATE cctv_cameras
                    SET name = ?, ip_address = ?, port = ?, username = ?, password = ?,
                        location = ?, protocol = ?, enabled = ?
                    WHERE cam_id = ?
                    """,
                    (
                        str(cam.get("name", "")).strip() or "監控鏡頭",
                        str(cam.get("ip_address", "")).strip(),
                        int(cam.get("port", 554) or 554),
                        user,
                        stored_pass,
                        str(cam.get("location", "")).strip(),
                        str(cam.get("protocol", "RTSP")).strip() or "RTSP",
                        1 if cam.get("enabled", True) else 0,
                        cam_id,
                    ),
                )
                return cam_id
            cur = conn.execute(
                """
                INSERT INTO cctv_cameras (
                    name, ip_address, port, stream_url, username, password,
                    location, protocol, enabled, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(cam.get("name", "")).strip() or "監控鏡頭",
                    str(cam.get("ip_address", "")).strip(),
                    int(cam.get("port", 554) or 554),
                    clean_url,
                    user,
                    stored_pass,
                    str(cam.get("location", "")).strip(),
                    str(cam.get("protocol", "RTSP")).strip() or "RTSP",
                    1 if cam.get("enabled", True) else 0,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_cctv_cameras(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM cctv_cameras"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY cam_id ASC"
        with self.connect() as conn:
            rows = [dict(r) for r in conn.execute(sql).fetchall()]
        for r in rows:
            raw_p = str(r.get("password") or "")
            if raw_p and is_encrypted_secret(raw_p):
                try:
                    r["password"] = decrypt_secret(raw_p)
                except Exception:
                    r["password"] = ""
        return rows

    def delete_cctv_camera(self, cam_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM cctv_cameras WHERE cam_id = ?", (int(cam_id),))

    def clear_demo_cctv_cameras(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM cctv_cameras WHERE stream_url LIKE 'demo://%'")

    # ------------------------------------------------------------------
    # Module 10: Cleaning Inventory & Stock Logs
    # ------------------------------------------------------------------
    def adjust_inventory_item(
        self,
        name: str,
        delta: float = 0.0,
        set_qty: Optional[float] = None,
        unit: str = "",
        category: str = "",
        location: str = "",
        min_stock: Optional[float] = None,
        note: str = "",
        action: str = "入庫",
    ) -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("物資名稱不可為空")
        if not math.isfinite(float(delta)):
            raise ValueError("變動數量必須為有效數字")
        if set_qty is not None and not math.isfinite(float(set_qty)):
            raise ValueError("盤點數量必須為有效數字")
        if min_stock is not None and not math.isfinite(float(min_stock)):
            raise ValueError("安全庫存必須為有效數字")
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM inventory_items WHERE LOWER(name) = LOWER(?)", (clean_name,)
            ).fetchone()
            if row:
                item_id = int(row["item_id"])
                old_qty = float(row["quantity"] or 0.0)
                new_qty = max(0.0, float(set_qty)) if set_qty is not None else max(0.0, old_qty + float(delta))
                actual_delta = new_qty - old_qty
                new_unit = str(unit or "").strip() or str(row["unit"] or "個")
                new_cat = str(category or "").strip() or str(row["category"] or "清潔耗材")
                new_loc = str(location or "").strip() or str(row["location"] or "總倉")
                new_min = float(min_stock) if min_stock is not None else float(row["min_stock"] or 5.0)
                conn.execute(
                    """
                    UPDATE inventory_items
                    SET category = ?, quantity = ?, unit = ?, min_stock = ?, location = ?,
                        last_note = ?, updated_at = ?
                    WHERE item_id = ?
                    """,
                    (new_cat, new_qty, new_unit, new_min, new_loc, note.strip(), now, item_id),
                )
            else:
                new_qty = max(0.0, float(set_qty)) if set_qty is not None else max(0.0, float(delta))
                actual_delta = new_qty
                new_unit = str(unit or "").strip() or "個"
                new_cat = str(category or "").strip() or "清潔耗材"
                new_loc = str(location or "").strip() or "總倉"
                new_min = float(min_stock) if min_stock is not None else 5.0
                cur = conn.execute(
                    """
                    INSERT INTO inventory_items (
                        name, category, quantity, unit, min_stock, location, last_note, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (clean_name, new_cat, new_qty, new_unit, new_min, new_loc, note.strip(), now),
                )
                item_id = int(cur.lastrowid)

            conn.execute(
                """
                INSERT INTO inventory_logs (item_id, item_name, action, delta, after_qty, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (item_id, clean_name, action, actual_delta, new_qty, note.strip(), now),
            )
            saved = conn.execute(
                "SELECT * FROM inventory_items WHERE item_id = ?", (item_id,)
            ).fetchone()
            return dict(saved)

    def list_inventory_items(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM inventory_items ORDER BY updated_at DESC, item_id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def list_inventory_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM inventory_logs ORDER BY log_id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_inventory_item(self, item_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM inventory_items WHERE item_id = ?", (int(item_id),))

    def attach_inventory_photos(
        self,
        item_id: int,
        new_paths: List[str],
        note: str = "",
    ) -> Dict[str, Any]:
        """Append permanent photo paths to an inventory item and record an audit log entry."""
        clean_new = [str(p).strip() for p in new_paths if str(p).strip()]
        if not clean_new:
            raise ValueError("未提供有效照片路徑")
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM inventory_items WHERE item_id = ?", (int(item_id),)
            ).fetchone()
            if not row:
                raise ValueError(f"找不到物資編號 #{item_id}")
            existing: List[str] = []
            raw_existing = str(row["photo_paths"] or "").strip()
            if raw_existing:
                try:
                    parsed = json.loads(raw_existing)
                    if isinstance(parsed, list):
                        existing = [str(x) for x in parsed if str(x).strip()]
                except Exception:
                    existing = [raw_existing]
            merged = list(existing)
            for p in clean_new:
                if p not in merged:
                    merged.append(p)
            conn.execute(
                """
                UPDATE inventory_items
                SET photo_paths = ?, last_note = CASE WHEN ? != '' THEN ? ELSE last_note END, updated_at = ?
                WHERE item_id = ?
                """,
                (json.dumps(merged, ensure_ascii=False), note.strip(), note.strip(), now, int(item_id)),
            )
            conn.execute(
                """
                INSERT INTO inventory_logs (item_id, item_name, action, delta, after_qty, note, photo_paths, created_at)
                VALUES (?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    int(item_id),
                    str(row["name"]),
                    f"匯入照片 (+{len(clean_new)}張)",
                    float(row["quantity"] or 0.0),
                    note.strip() or f"匯入 {len(clean_new)} 張庫存照片",
                    json.dumps(clean_new, ensure_ascii=False),
                    now,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM inventory_items WHERE item_id = ?", (int(item_id),)
            ).fetchone()
            return dict(saved)

    # ------------------------------------------------------------------
    # Cross-Module Workspace Memory (Self-Learning)
    # ------------------------------------------------------------------
    def upsert_workspace_memory(self, mem_key: str, category: str, summary: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO workspace_memory (mem_key, category, summary, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(mem_key) DO UPDATE SET
                    category = excluded.category,
                    summary = excluded.summary,
                    updated_at = excluded.updated_at
                """,
                (mem_key.strip(), category.strip(), summary.strip(), now),
            )

    def list_workspace_memory(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workspace_memory ORDER BY updated_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Persistent User Habits & Preference Learning
    # ------------------------------------------------------------------
    def record_user_habit(
        self,
        domain: str,
        habit_key: str,
        instruction: str,
        source: str = "auto",
    ) -> Dict[str, Any]:
        clean_domain = str(domain or "general").strip() or "general"
        clean_key = str(habit_key or "").strip()[:120]
        clean_inst = str(instruction or "").strip()[:300]
        clean_src = "user" if str(source).strip().lower() == "user" else "auto"
        if not clean_key or not clean_inst:
            raise ValueError("習慣鍵與內容不可為空")
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO user_habits (domain, habit_key, instruction, source, hit_count, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(habit_key) DO UPDATE SET
                    domain = excluded.domain,
                    instruction = excluded.instruction,
                    source = CASE WHEN user_habits.source = 'user' THEN 'user' ELSE excluded.source END,
                    hit_count = user_habits.hit_count + 1,
                    updated_at = excluded.updated_at
                """,
                (clean_domain, clean_key, clean_inst, clean_src, now),
            )
            row = conn.execute(
                "SELECT * FROM user_habits WHERE habit_key = ?", (clean_key,)
            ).fetchone()
            return dict(row)

    def list_user_habits(self, domain: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if domain:
                rows = conn.execute(
                    """
                    SELECT * FROM user_habits
                    WHERE domain = ? OR domain = 'general'
                    ORDER BY CASE WHEN source = 'user' THEN 0 ELSE 1 END, hit_count DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (domain.strip(), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM user_habits
                    ORDER BY CASE WHEN source = 'user' THEN 0 ELSE 1 END, hit_count DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_user_habit(self, habit_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM user_habits WHERE habit_id = ?", (int(habit_id),))
