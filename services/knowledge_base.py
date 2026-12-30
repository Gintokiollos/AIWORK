"""Module 2: Company Knowledge Base (RAG with RBAC role isolation, FTS5 + Embedding hybrid, strict citations)."""

from __future__ import annotations

import json
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.db import WorkbenchDB
from core.embedding_adapter import EmbeddingAdapter, cosine_similarity
from core.file_parsers import SUPPORTED_DOC_EXTENSIONS, parse_document
from core.llm_adapter import LLMAdapter
from core.sanitize import sanitize_filename_with_ext


ROLE_PERMISSIONS: Dict[str, List[str]] = {
    "public": ["public"],
    "sales": ["public", "sales"],
    "hr": ["public", "hr"],
    "finance": ["public", "finance"],
    "admin": ["public", "sales", "hr", "finance", "admin"],
}

STOPWORDS = {
    "請問", "什麼", "多少", "如何", "怎麼", "是否", "可以", "我們", "公司",
    "目前", "資料", "文件", "內容", "說明", "一下", "關於", "哪些", "哪裡",
    "員工", "標準", "規定", "辦法", "流程", "政策", "制度", "部門", "企業",
    "有幾", "幾個", "幾組", "幾台", "幾種", "特色", "主要", "業務", "支援",
    "的", "了", "嗎", "呢", "是", "在", "有", "和", "與", "及", "對", "為", "個", "幾",
}


@dataclass
class RetrievedChunk:
    chunk_id: int
    filename: str
    chunk_index: int
    page_or_section: str
    access_role: str
    content: str
    score: float

    @property
    def citation_tag(self) -> str:
        return f"[來源：{self.filename} #{self.page_or_section}]"


@dataclass
class KnowledgeAnswer:
    question: str
    user_role: str
    has_sufficient_evidence: bool
    answer: str
    citations: List[RetrievedChunk] = field(default_factory=list)
    candidate_files: List[str] = field(default_factory=list)
    retrieval_mode: str = "FTS5"


def _extract_query_terms(question: str) -> List[str]:
    """Extract alphanumeric model codes and cleaned CJK keywords/bigrams without inflating denominator."""
    terms: List[str] = []
    # 1. English / numeric / model codes (high specificity)
    for m in re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]{1,}", question):
        terms.append(m.lower())
    # 2. CJK segments -> strip multi-char stopwords first, then extract compact keywords & bigrams
    multi_sw = sorted((sw for sw in STOPWORDS if len(sw) >= 2), key=len, reverse=True)
    for seg in re.findall(r"[\u4e00-\u9fff]+", question):
        cleaned = seg
        for sw in multi_sw:
            cleaned = cleaned.replace(sw, " ")
        # Also split around single-char filler particles like 的/有/是/個/幾
        cleaned = re.sub(r"[的了嗎呢是在有和與及對為個幾]", " ", cleaned)
        for piece in cleaned.split():
            if len(piece) == 1:
                if piece not in STOPWORDS:
                    terms.append(piece)
            elif len(piece) <= 4:
                if piece not in STOPWORDS:
                    terms.append(piece)
                for i in range(len(piece) - 1):
                    bg = piece[i : i + 2]
                    if bg not in STOPWORDS:
                        terms.append(bg)
            else:
                # For long unsegmented CJK clauses, prefer 2-char chunks (non-overlapping + sliding)
                # without adding the whole long unsegmented clause as a rigid literal term
                for i in range(0, len(piece) - 1):
                    bg = piece[i : i + 2]
                    if bg not in STOPWORDS:
                        terms.append(bg)
    # Deduplicate while preserving order
    seen = set()
    uniq = []
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def _chunk_sections(
    sections: List[tuple[str, str]], max_chars: int = 450
) -> List[Dict[str, Any]]:
    safe_max = max(1, int(max_chars))
    overlap = min(60, max(0, safe_max // 4))
    step = max(1, safe_max - overlap)
    chunks: List[Dict[str, Any]] = []
    for label, text in sections:
        clean = text.strip()
        if not clean:
            continue
        if len(clean) <= safe_max:
            chunks.append({"page_or_section": label, "content": clean})
        else:
            start = 0
            part = 1
            while start < len(clean):
                end = min(start + safe_max, len(clean))
                sub = clean[start:end].strip()
                if sub:
                    chunks.append({"page_or_section": f"{label}-{part}", "content": sub})
                    part += 1
                if end >= len(clean):
                    break
                start += step
    return chunks


class KnowledgeBaseService:
    """Company knowledge base with role-based access control, hybrid retrieval, and strict grounding."""

    def __init__(
        self,
        db: WorkbenchDB,
        llm: LLMAdapter,
        embedding: Optional[EmbeddingAdapter] = None,
        score_threshold: float = 0.42,
    ) -> None:
        self.db = db
        self.llm = llm
        self.embedding = embedding
        self.score_threshold = score_threshold

    def allowed_roles_for(self, user_role: str) -> List[str]:
        role = (user_role or "public").strip().lower()
        if role == "admin":
            # Admin always sees built-in roles PLUS any custom/non-standard roles stored in DB
            return list(dict.fromkeys(ROLE_PERMISSIONS["admin"] + self.db.list_kb_roles()))
        if role in ROLE_PERMISSIONS:
            return ROLE_PERMISSIONS[role]
        # Custom role sees public + its own role
        return ["public", role] if role else ["public"]

    @staticmethod
    def collect_supported_files(folder_path: Path | str) -> tuple[List[Path], int]:
        """Recursively scan a folder for all supported KB documents, skipping temp/hidden files.

        Returns (supported_files, skipped_count).
        """
        root = Path(folder_path)
        if not root.exists() or not root.is_dir():
            return [], 0
        supported: List[Path] = []
        skipped = 0
        for child in sorted(root.rglob("*")):
            if not child.is_file():
                continue
            rel_parts = child.relative_to(root).parts
            if any(part.startswith(".") for part in rel_parts) or child.name.startswith("~$"):
                skipped += 1
                continue
            if child.suffix.lower() in SUPPORTED_DOC_EXTENSIONS:
                supported.append(child)
            else:
                skipped += 1
        return supported, skipped

    def index_folder(
        self,
        folder_path: Path | str,
        access_role: str = "public",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Recursively find all supported documents in a folder and index them into the knowledge base."""
        supported, skipped = self.collect_supported_files(folder_path)
        if not supported:
            return {
                "indexed_docs": 0,
                "total_chunks": 0,
                "scanned_files": 0,
                "skipped_files": skipped,
                "warnings": [f"資料夾中未找到支援的文件格式（已略過 {skipped} 個其他檔案）。"],
            }
        pairs = [(p, access_role) for p in supported]
        summary = self.index_files(
            pairs,
            is_demo=False,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        summary["scanned_files"] = len(supported)
        summary["skipped_files"] = skipped
        return summary

    def export_kb_package(
        self,
        output_zip_path: Path | str,
        include_originals: bool = True,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Export the entire local knowledge base (index + chunks + original files) to a portable .zip."""
        docs = self.db.list_kb_documents()
        if not docs:
            raise ValueError("目前知識庫沒有任何已讀入的文件，無法匯出知識庫包。")

        out_zip = Path(output_zip_path)
        if out_zip.suffix.lower() != ".zip":
            out_zip = out_zip.with_suffix(".zip")
        out_zip.parent.mkdir(parents=True, exist_ok=True)

        manifest_docs: List[Dict[str, Any]] = []
        total_chunks = 0
        originals_added = 0
        max_orig_bytes = 50 * 1024 * 1024  # 50 MB per original attachment safety cap

        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            total = len(docs)
            for idx, d in enumerate(docs, start=1):
                if cancel_check and cancel_check():
                    raise InterruptedError("使用者已取消匯出知識庫包")
                doc_id = int(d["doc_id"])
                fname = str(d["filename"])
                if progress_cb:
                    progress_cb(idx, total, f"正在打包知識庫 ({idx}/{total})：{fname}")
                raw_chunks = self.db.get_kb_chunks_for_doc(doc_id)
                chunk_entries: List[Dict[str, Any]] = []
                for ch in raw_chunks:
                    emb_val: Any = None
                    emb_raw = str(ch.get("embedding_json") or "").strip()
                    if emb_raw:
                        try:
                            emb_val = json.loads(emb_raw)
                        except Exception:
                            emb_val = None
                    entry: Dict[str, Any] = {
                        "page_or_section": str(ch.get("page_or_section") or ""),
                        "content": str(ch.get("content") or ""),
                    }
                    if emb_val:
                        entry["embedding"] = emb_val
                    chunk_entries.append(entry)
                total_chunks += len(chunk_entries)

                bundled_orig = ""
                if include_originals:
                    src_p = Path(str(d.get("source_path") or ""))
                    if src_p.is_file():
                        try:
                            if src_p.stat().st_size <= max_orig_bytes:
                                safe_name = sanitize_filename_with_ext(
                                    src_p.name, f"doc_{doc_id}", src_p.suffix or ".bin"
                                )
                                arc_name = f"originals/{doc_id}_{safe_name}"
                                zf.write(src_p, arcname=arc_name)
                                bundled_orig = arc_name
                                originals_added += 1
                        except Exception:
                            pass

                manifest_docs.append(
                    {
                        "filename": fname,
                        "access_role": str(d.get("access_role") or "public"),
                        "indexed_at": str(d.get("indexed_at") or ""),
                        "original_archive_path": bundled_orig,
                        "chunks": chunk_entries,
                    }
                )

            manifest = {
                "format_version": 1,
                "app": "AIWORK",
                "exported_at": datetime.now().isoformat(timespec="seconds"),
                "doc_count": len(manifest_docs),
                "chunk_count": total_chunks,
                "documents": manifest_docs,
            }
            zf.writestr("kb_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

        self.db.log_task(
            module="企業知識庫",
            title=f"匯出知識庫包：{out_zip.name}",
            status="完成",
            summary=f"打包 {len(manifest_docs)} 份文件、{total_chunks} 個片段（附帶原檔 {originals_added} 份）",
            output_path=str(out_zip.resolve()),
        )
        return {
            "zip_path": str(out_zip.resolve()),
            "doc_count": len(manifest_docs),
            "chunk_count": total_chunks,
            "originals_added": originals_added,
        }

    def import_kb_package(
        self,
        zip_path: Path | str,
        replace_existing: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Import a portable AIWORK KB .zip package (or a plain .zip of raw documents) into the local KB."""
        zp = Path(zip_path)
        if not zp.exists() or not zp.is_file():
            raise FileNotFoundError(f"找不到知識庫壓縮檔：{zp}")

        with zipfile.ZipFile(zp, "r") as zf:
            names = zf.namelist()
            # Guard against Zip Slip in all entries
            for name in names:
                norm = name.replace("\\", "/")
                if norm.startswith("/") or ".." in norm.split("/"):
                    raise ValueError(f"壓縮檔包含不安全路徑：{name}")

            if "kb_manifest.json" in names:
                raw_manifest = zf.read("kb_manifest.json").decode("utf-8", errors="replace")
                manifest = json.loads(raw_manifest)
                docs = manifest.get("documents")
                if not isinstance(docs, list):
                    raise ValueError("知識庫壓縮檔格式無效（缺少 documents 列表）。")
                if replace_existing:
                    self.db.clear_kb()

                imported_docs = 0
                total_chunks = 0
                total = len(docs)
                for idx, d in enumerate(docs, start=1):
                    if cancel_check and cancel_check():
                        raise InterruptedError("使用者已取消匯入知識庫包")
                    if not isinstance(d, dict):
                        continue
                    fname = str(d.get("filename") or "").strip()
                    chunks = d.get("chunks")
                    if not fname or not isinstance(chunks, list) or not chunks:
                        continue
                    if progress_cb:
                        progress_cb(idx, total, f"正在匯入知識庫 ({idx}/{total})：{fname}")
                    valid_chunks = [
                        {
                            "page_or_section": str(ch.get("page_or_section") or f"段落 {i}"),
                            "content": str(ch.get("content") or ""),
                            **({"embedding": ch["embedding"]} if ch.get("embedding") else {}),
                        }
                        for i, ch in enumerate(chunks, start=1)
                        if isinstance(ch, dict) and str(ch.get("content") or "").strip()
                    ]
                    if not valid_chunks:
                        continue
                    role = str(d.get("access_role") or "public").strip().lower() or "public"
                    self.db.add_kb_document(
                        filename=fname,
                        source_path=f"{zp.resolve()}#{fname}",
                        access_role=role,
                        chunks=valid_chunks,
                        is_demo=False,
                    )
                    imported_docs += 1
                    total_chunks += len(valid_chunks)

                self.db.log_task(
                    module="企業知識庫",
                    title=f"匯入知識庫包：{zp.name}",
                    status="完成",
                    summary=f"匯入 {imported_docs} 份文件、{total_chunks} 個片段（{'覆蓋模式' if replace_existing else '合併模式'}）",
                    output_path=str(zp.resolve()),
                )
                return {
                    "indexed_docs": imported_docs,
                    "total_chunks": total_chunks,
                    "mode": "manifest",
                    "warnings": [],
                }

            # Fallback: plain .zip of raw documents -> safely extract to temp dir and index with stable virtual source_path
            if replace_existing:
                self.db.clear_kb()
            with tempfile.TemporaryDirectory(prefix="aiwork_kb_zip_") as td:
                td_path = Path(td).resolve()
                for info in zf.infolist():
                    dest = (td_path / info.filename).resolve()
                    dest.relative_to(td_path)
                zf.extractall(td_path)
                supported, skipped = self.collect_supported_files(td_path)
                if not supported:
                    return {
                        "indexed_docs": 0,
                        "total_chunks": 0,
                        "scanned_files": 0,
                        "skipped_files": skipped,
                        "mode": "raw_zip",
                        "warnings": [f"壓縮檔中未找到支援的文件格式（已略過 {skipped} 個其他檔案）。"],
                    }
                override_map = {
                    p.resolve(): f"{zp.resolve()}#{p.resolve().relative_to(td_path).as_posix()}"
                    for p in supported
                }
                summary = self.index_files(
                    [(p, "public") for p in supported],
                    is_demo=False,
                    progress_cb=progress_cb,
                    cancel_check=cancel_check,
                    source_path_override=override_map,
                )
                summary["scanned_files"] = len(supported)
                summary["skipped_files"] = skipped
                summary["mode"] = "raw_zip"
                return summary

    def index_files(
        self,
        files_with_roles: List[tuple[Path | str, str]],
        is_demo: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        source_path_override: Optional[Dict[Path, str]] = None,
    ) -> Dict[str, Any]:
        indexed_docs = 0
        total_chunks = 0
        warnings: List[str] = []
        total = len(files_with_roles)

        for idx, (file_path, role) in enumerate(files_with_roles, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消知識庫索引")
            p = Path(file_path)
            if progress_cb:
                progress_cb(idx, total, f"正在建立索引 ({idx}/{total})：{p.name}")

            vision_ocr = self.llm.ocr_image_bytes if self.llm.is_live else None
            parsed = parse_document(p, vision_ocr_fn=vision_ocr)
            if parsed.is_empty:
                warnings.append(f"{p.name}：{parsed.warning or '內容為空，略過索引'}")
                continue

            chunks = _chunk_sections(parsed.sections)
            if self.embedding and self.embedding.is_available:
                vectors = self.embedding.embed_texts([c["content"] for c in chunks])
                if vectors and len(vectors) == len(chunks):
                    for ch, vec in zip(chunks, vectors):
                        ch["embedding"] = vec

            resolved_src = parsed.path.resolve()
            effective_source = (
                source_path_override.get(resolved_src, str(resolved_src))
                if source_path_override
                else str(resolved_src)
            )
            self.db.add_kb_document(
                filename=parsed.filename,
                source_path=effective_source,
                access_role=(role or "public").strip().lower(),
                chunks=chunks,
                is_demo=is_demo,
            )
            indexed_docs += 1
            total_chunks += len(chunks)

        self.db.log_task(
            module="公司數據記憶庫",
            title=f"索引 {indexed_docs} 份文件",
            status="完成",
            summary=f"共建立 {total_chunks} 個知識片段",
        )
        return {
            "indexed_docs": indexed_docs,
            "total_chunks": total_chunks,
            "warnings": warnings,
        }

    def retrieve(
        self, question: str, user_role: str = "public", top_k: int = 5
    ) -> tuple[List[RetrievedChunk], str]:
        allowed = self.allowed_roles_for(user_role)
        if self.db.count_kb_chunks_by_roles(allowed) == 0:
            return [], "FTS5"

        terms = _extract_query_terms(question)
        code_terms = [t for t in terms if re.match(r"^[a-z0-9][a-z0-9._-]+$", t)]
        cjk_terms = [t for t in terms if t not in code_terms]

        # 1. FTS5 pre-filtered candidate retrieval (prioritize alphanumeric model codes first so tail codes aren't dropped)
        fts_terms: List[str] = []
        for t in code_terms:
            fts_terms.append(t)
        for t in cjk_terms:
            fts_terms.extend(list(t))
        fts_hits = self.db.fts_search_chunks(fts_terms, allowed, limit=max(40, top_k * 10))
        fts_rank_bonus: Dict[int, float] = {}
        candidate_map: Dict[int, Dict[str, Any]] = {}
        for rank, row in enumerate(fts_hits):
            cid = int(row["chunk_id"])
            candidate_map[cid] = row
            fts_rank_bonus[cid] = max(0.05, 0.25 - rank * 0.008)

        # 2. Optional embedding vector similarity (NumPy vectorized when available)
        query_vec: Optional[List[float]] = None
        vec_sims: Dict[int, float] = {}
        retrieval_mode = "FTS5"
        if self.embedding and self.embedding.is_available:
            vecs = self.embedding.embed_texts([question])
            if vecs:
                query_vec = vecs[0]
                retrieval_mode = "FTS5 + Embedding 混合檢索"
                emb_rows = self.db.get_kb_chunks_with_embeddings(allowed)
                if emb_rows:
                    try:
                        import numpy as np

                        q_arr = np.asarray(query_vec, dtype=np.float32)
                        q_norm = float(np.linalg.norm(q_arr))
                        if q_norm > 0:
                            mat = []
                            valid_rows = []
                            for r in emb_rows:
                                try:
                                    v = json.loads(r["embedding_json"])
                                    if len(v) == len(query_vec):
                                        mat.append(v)
                                        valid_rows.append(r)
                                except Exception:
                                    continue
                            if mat:
                                m_arr = np.asarray(mat, dtype=np.float32)
                                norms = np.linalg.norm(m_arr, axis=1)
                                sims = np.where(norms > 0, (m_arr @ q_arr) / (norms * q_norm), 0.0)
                                top_idx = np.argsort(sims)[::-1][: max(30, top_k * 6)]
                                for idx in top_idx:
                                    r = valid_rows[int(idx)]
                                    cid = int(r["chunk_id"])
                                    vec_sims[cid] = max(0.0, float(sims[int(idx)]))
                                    candidate_map.setdefault(cid, r)
                    except Exception:
                        for r in emb_rows:
                            try:
                                c_vec = json.loads(r["embedding_json"])
                                sim = max(0.0, cosine_similarity(query_vec, c_vec))
                                cid = int(r["chunk_id"])
                                vec_sims[cid] = sim
                                if sim >= 0.35:
                                    candidate_map.setdefault(cid, r)
                            except Exception:
                                continue

        if not candidate_map:
            return [], retrieval_mode

        scored: List[RetrievedChunk] = []
        for cid, row in candidate_map.items():
            content_lower = f"{row['filename']} {row['content']}".lower()
            if terms:
                # Score alphanumeric model codes separately from CJK bigrams so overlapping
                # cross-word CJK bigrams don't drown out an exact model code + domain term hit.
                code_hits = [t for t in code_terms if t in content_lower]
                cjk_hits = [t for t in cjk_terms if t in content_lower]
                # Count unique covered characters among matched CJK terms to avoid overlap penalty
                if cjk_terms:
                    q_cjk_chars = set("".join(cjk_terms))
                    hit_cjk_chars = set("".join(cjk_hits))
                    char_cov = len(hit_cjk_chars) / max(1, len(q_cjk_chars))
                    term_cov = len(cjk_hits) / max(1, len(cjk_terms))
                    cjk_score = max(term_cov, char_cov * 0.85)
                else:
                    cjk_score = 0.0

                if code_terms and cjk_terms:
                    code_cov = len(code_hits) / len(code_terms)
                    # Require both code match and meaningful CJK match for high score;
                    # if code matched + at least 1 CJK term matched, give strong technical-spec score.
                    if code_hits and cjk_hits:
                        lexical_score = min(1.0, 0.50 * code_cov + 0.50 * max(cjk_score, 0.45))
                    else:
                        lexical_score = 0.45 * code_cov + 0.55 * cjk_score
                elif code_terms:
                    lexical_score = len(code_hits) / len(code_terms)
                else:
                    lexical_score = cjk_score
            else:
                lexical_score = 0.0

            bonus = fts_rank_bonus.get(cid, 0.0) if lexical_score >= 0.25 else 0.0
            score = min(1.0, lexical_score * 0.85 + bonus * 0.5)

            if cid in vec_sims:
                score = min(1.0, 0.55 * score + 0.45 * vec_sims[cid])

            scored.append(
                RetrievedChunk(
                    chunk_id=cid,
                    filename=str(row["filename"]),
                    chunk_index=int(row["chunk_index"]),
                    page_or_section=str(row["page_or_section"]),
                    access_role=str(row["access_role"]),
                    content=str(row["content"]),
                    score=round(score, 4),
                )
            )

        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:top_k], retrieval_mode

    def _try_answer_catalog_count(
        self, question: str, user_role: str
    ) -> Optional[KnowledgeAnswer]:
        """Only short-circuit for pure KB file-count/listing queries (never intercept content questions like prices/specs)."""
        q = (question or "").strip()
        if not re.search(r"(?:知識庫|記憶庫|檔案|文件)", q):
            return None
        if not re.search(r"(?:有多少|幾份|幾個|幾本|幾筆|一共|總共|有哪些|有甚麼|有什麼|列出|清單)", q):
            return None
        # If user asks about actual content (prices, specs, details, comparisons), let AI read the files!
        if re.search(r"(?:價格|單價|多少錢|費用|報價多少|規格|參數|功能|條款|比較|差異|介紹|怎麼|如何|內容)", q):
            return None
        allowed = self.allowed_roles_for(user_role)
        docs = [d for d in self.db.list_kb_documents() if d.get("access_role") in allowed]
        if not docs:
            return None

        # Strip boilerplate question words to isolate optional filename filter (e.g. "型錄", "報價", "合約")
        target = re.sub(
            r"(?:請問|幫我查|幫我找|查詢|知識庫|記憶庫|系統|目前|裡面|裏面|之中|裡|裏|中|一共有|一共|總共有|總共|共有|有|多少|幾份|幾個|幾本|幾筆|幾種|幾款|哪幾|份|個|本|筆|種|款|哪些|甚麼|什麼|列出|清單|全部|所有|文件|檔案|資料|呢|嗎|[？?。，,！!\s])+",
            "",
            q,
        ).strip()

        if target:
            matched = [d for d in docs if target.lower() in str(d.get("filename") or "").lower()]
            # If a compound phrase like "裝置型錄" misses verbatim, try its 2-char sub-tokens (e.g. "型錄")
            if not matched and len(target) >= 3:
                sub_tokens = [target[i : i + 2] for i in range(0, len(target) - 1)]
                matched = [
                    d for d in docs
                    if any(tok.lower() in str(d.get("filename") or "").lower() for tok in sub_tokens)
                ]
            if not matched:
                return None  # Let normal chunk retrieval handle content-level questions
            header = f"知識庫中共有 **{len(matched)} 份**符合「{target}」的文件："
        else:
            matched = docs
            header = f"知識庫中目前共有 **{len(matched)} 份**文件："

        lines = [header, ""]
        cites: List[RetrievedChunk] = []
        for idx, d in enumerate(matched, start=1):
            fname = str(d.get("filename") or "")
            cnt = int(d.get("chunk_count") or 0)
            lines.append(f"{idx}. **{fname}**（{cnt} 個片段）")
            cites.append(
                RetrievedChunk(
                    chunk_id=int(d["doc_id"]),
                    filename=fname,
                    chunk_index=0,
                    page_or_section="文件目錄",
                    access_role=str(d.get("access_role") or "public"),
                    content=f"已索引文件：{fname}（共 {cnt} 個片段）",
                    score=1.0,
                )
            )
        return KnowledgeAnswer(
            question=question,
            user_role=user_role,
            has_sufficient_evidence=True,
            answer="\n".join(lines),
            citations=cites,
            candidate_files=[c.filename for c in cites[:5]],
            retrieval_mode="文件目錄精準統計",
        )

    def _ai_retrieve_relevant_chunks(
        self,
        question: str,
        user_role: str,
        max_docs: int = 6,
        max_chunks: int = 22,
        max_hops: int = 2,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> tuple[List[RetrievedChunk], int]:
        """AI-first 2-hop autonomous retrieval:
        Hop 1: AI picks initial relevant docs from catalog.
        Hop 2: After reading Hop 1 content, AI may autonomously pull follow-up docs (e.g. specs/brochures for items found in a pricelist).
        Returns (chunks, hops_used).
        """
        if not self.llm.is_live:
            return [], 0
        allowed = self.allowed_roles_for(user_role)
        docs = [d for d in self.db.list_kb_documents() if d.get("access_role") in allowed]
        if not docs:
            return [], 0

        doc_map = {int(d["doc_id"]): d for d in docs}
        catalog_lines: Dict[int, str] = {}
        for d in docs[:60]:
            did = int(d["doc_id"])
            chunks = self.db.get_kb_chunks_for_doc(did)
            preview = re.sub(r"\s+", " ", str(chunks[0].get("content") or "") if chunks else "")[:90]
            catalog_lines[did] = f"[{did}] {d.get('filename', '')} — {preview}"

        def _collect_doc_chunks(
            raw_ids: list, seen_dids: set[int], per_doc_cap: int, remaining_budget: int
        ) -> List[RetrievedChunk]:
            out: List[RetrievedChunk] = []
            for raw_id in raw_ids[:max_docs]:
                try:
                    did = int(raw_id)
                except (TypeError, ValueError):
                    continue
                if did in seen_dids or did not in doc_map:
                    continue
                seen_dids.add(did)
                d = doc_map[did]
                for ch in self.db.get_kb_chunks_for_doc(did)[:per_doc_cap]:
                    out.append(
                        RetrievedChunk(
                            chunk_id=int(ch["chunk_id"]),
                            filename=str(d.get("filename") or ""),
                            chunk_index=int(ch.get("chunk_index") or 0),
                            page_or_section=str(ch.get("page_or_section") or "段落 1"),
                            access_role=str(d.get("access_role") or "public"),
                            content=str(ch.get("content") or ""),
                            score=0.95,
                        )
                    )
                    if len(out) >= remaining_budget:
                        return out
            return out

        # ---- Hop 1: Initial AI document selection ----
        sys_p1 = (
            "你是企業知識庫的 AI 檢索路由員。請理解員工的真正意圖，從下方『文件目錄』中挑出最直接相關的文件編號 `doc_ids`（最多 6 個）。\n"
            "例如問「公司產品與價格」時，應挑出產品報價明細、產品型錄或公司簡介，不要挑行政手冊或報銷規定。\n"
            "若知識庫中完全沒有相關文件，請回傳空陣列 []。\n"
            '只輸出 JSON：{"doc_ids": [1, 2]}'
        )
        usr_p1 = f"員工提問：{question}\n\n文件目錄：\n" + "\n".join(catalog_lines.values())
        try:
            data1 = self.llm.complete_json(sys_p1, usr_p1, max_retries=1)
            ids1 = data1.get("doc_ids") if isinstance(data1, dict) else []
            if not isinstance(ids1, list) or not ids1:
                return [], 0
        except Exception:
            return [], 0

        seen_dids: set[int] = set()
        hop1_budget = max(8, max_chunks - 8)
        per_doc_1 = max(2, hop1_budget // max(1, min(len(ids1), max_docs)))
        picked = _collect_doc_chunks(ids1, seen_dids, per_doc_1, hop1_budget)
        if not picked:
            return [], 0

        hops_used = 1
        # ---- Hop 2: Autonomous follow-up lookup if unread docs may enrich Hop 1 findings ----
        unread_lines = [line for did, line in catalog_lines.items() if did not in seen_dids]
        if max_hops >= 2 and unread_lines and len(picked) < max_chunks:
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消知識庫查詢")
            if progress_cb:
                progress_cb(1, 2, "AI 已讀完首輪文件，正在判斷是否需進一步追查關聯資料…")
            hop1_digest = "\n".join(
                f"- {c.filename} ({c.page_or_section}): {' '.join(c.content.split())[:180]}"
                for c in picked[:8]
            )
            sys_p2 = (
                "你是企業知識庫的 AI 深度追查員。你剛讀完第 1 輪檔案，請檢查內容中提到的商品、型號、專案或名詞：\n"
                "如果下方『尚未讀取的文件』裡還有能補充細節的相關資料（例如看了價目表發現有某型號商品，進一步調閱該商品的型錄／規格書），"
                "請回傳要追加調閱的 `more_doc_ids`（最多 5 個）；若第 1 輪資料已完整足夠回答問題，請回傳空陣列 []。\n"
                '只輸出 JSON：{"more_doc_ids": [3, 4]}'
            )
            usr_p2 = (
                f"員工提問：{question}\n\n"
                f"【第 1 輪已讀摘要】\n{hop1_digest}\n\n"
                f"【尚未讀取的文件目錄】\n" + "\n".join(unread_lines[:45])
            )
            try:
                data2 = self.llm.complete_json(sys_p2, usr_p2, max_retries=1)
                ids2 = data2.get("more_doc_ids") if isinstance(data2, dict) else []
                if isinstance(ids2, list) and ids2:
                    rem_budget = max_chunks - len(picked)
                    per_doc_2 = max(1, rem_budget // max(1, min(len(ids2), 5)))
                    extra = _collect_doc_chunks(ids2[:5], seen_dids, per_doc_2, rem_budget)
                    if extra:
                        picked.extend(extra)
                        hops_used = 2
            except Exception:
                pass

        return picked, hops_used

    def ask(
        self,
        question: str,
        user_role: str = "public",
        top_k: int = 5,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> KnowledgeAnswer:
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消知識庫查詢")
        if progress_cb:
            progress_cb(1, 2, "正在依權限過濾並以 AI 智慧檢索公司記憶庫…")

        catalog_ans = self._try_answer_catalog_count(question, user_role)
        if catalog_ans is not None:
            return catalog_ans

        ai_picked, ai_hops = self._ai_retrieve_relevant_chunks(
            question,
            user_role=user_role,
            max_docs=6,
            max_chunks=22,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        hits, mode = self.retrieve(question, user_role=user_role, top_k=top_k)
        if ai_picked:
            mode = "AI 多輪深度追查（2 輪）" if ai_hops >= 2 else "AI 智能選檔搜尋"
            seen_cids = {h.chunk_id for h in ai_picked}
            merged = list(ai_picked) + [h for h in hits if h.chunk_id not in seen_cids]
            hits = merged

        candidate_files = list(dict.fromkeys(h.filename for h in hits if h.score > 0))

        if not hits or hits[0].score < self.score_threshold:
            if not candidate_files:
                allowed = self.allowed_roles_for(user_role)
                docs = [
                    d["filename"]
                    for d in self.db.list_kb_documents()
                    if d["access_role"] in allowed
                ]
                candidate_files = docs[:3]
            cand_text = (
                "最接近候選檔：" + "、".join(candidate_files)
                if candidate_files
                else "目前權限範圍內尚無相關文件。"
            )
            return KnowledgeAnswer(
                question=question,
                user_role=user_role,
                has_sufficient_evidence=False,
                answer=f"目前記憶庫查無足夠資料，無法確認答案（系統嚴禁編造）。\n{cand_text}",
                citations=[],
                candidate_files=candidate_files,
                retrieval_mode=mode,
            )

        max_ctx = 22 if ai_picked else top_k
        relevant = [h for h in hits if h.score >= max(0.18, self.score_threshold * 0.7)][:max_ctx]
        if progress_cb:
            progress_cb(2, 2, "正在彙整回答與來源引用…")

        if self.llm.is_live or self.llm._raw_caller is not None:
            allowed = self.allowed_roles_for(user_role)
            catalog_names = [
                str(d.get("filename") or "")
                for d in self.db.list_kb_documents()
                if d.get("access_role") in allowed and d.get("filename")
            ]
            catalog_block = (
                f"目前知識庫已索引文件清單（共 {len(catalog_names)} 份）："
                + "、".join(catalog_names[:50])
                if catalog_names
                else ""
            )
            context_blocks = "\n\n".join(
                f"{h.citation_tag}\n{h.content}" for h in relevant
            )
            sys_prompt = (
                "你是企業內部知識庫助手。你只能根據提供的『已索引文件清單』與『記憶庫片段』回答問題，嚴禁編造以外的數據或事實。"
                "回答必須使用繁體中文，排版請用「### 項目／產品名稱」當小標題，下方用無序圓點「- 」列出重點說明（勿把標題和說明混成連續編號 1. 2. 3.），"
                "並在每個關鍵結論後附上引用標記，格式嚴格為 [來源：檔名 #片段]。"
                "如果片段與清單皆不足以回答問題，請明確回覆「目前記憶庫查無足夠資料」。"
            )
            usr_prompt = (
                f"員工提問：{question}\n\n"
                + (f"{catalog_block}\n\n" if catalog_block else "")
                + f"記憶庫片段：\n{context_blocks}"
            )
            try:
                answer_text = self.llm.complete_text(sys_prompt, usr_prompt, max_tokens=1100)
                if "[來源：" not in answer_text and "查無足夠資料" not in answer_text:
                    cites = " ".join(h.citation_tag for h in relevant[:2])
                    answer_text = f"{answer_text}\n\n引用來源：{cites}"
            except Exception:
                answer_text = self._extractive_answer(relevant)
        else:
            answer_text = self._extractive_answer(relevant)

        has_evidence = "查無足夠資料" not in answer_text
        return KnowledgeAnswer(
            question=question,
            user_role=user_role,
            has_sufficient_evidence=has_evidence,
            answer=answer_text,
            citations=relevant if has_evidence else [],
            candidate_files=candidate_files,
            retrieval_mode=mode,
        )

    @staticmethod
    def _extractive_answer(chunks: List[RetrievedChunk]) -> str:
        lines = ["根據公司記憶庫檢索結果，整理重點如下：", ""]
        for idx, ch in enumerate(chunks[:3], start=1):
            snippet = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", ch.content)
            snippet = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", snippet)
            snippet = re.sub(r"^#+\s*", "", snippet, flags=re.MULTILINE)
            snippet = re.sub(r"[*`]+", "", snippet)
            snippet = re.sub(r"\s*\|\s*", " · ", snippet)
            snippet = re.sub(r"\s+", " ", snippet).strip(" ·")
            if len(snippet) > 150:
                snippet = snippet[:150].rstrip() + "…"
            lines.append(f"{idx}. {snippet} **{ch.citation_tag}**")
        return "\n".join(lines)
