"""SQLite database initialization and CRUD operations for Company AI Workbench."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.paths import get_db_path
from core.sanitize import safe_float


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
                    float(quote.get("subtotal", 0)),
                    float(quote.get("discount_total", 0)),
                    float(quote.get("tax_total", 0)),
                    float(quote.get("grand_total", 0)),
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
