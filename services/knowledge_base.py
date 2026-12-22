"""Module 2: Company Knowledge Base (RAG with RBAC role isolation, FTS5 + Embedding hybrid, strict citations)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.db import WorkbenchDB
from core.embedding_adapter import EmbeddingAdapter, cosine_similarity
from core.file_parsers import SUPPORTED_DOC_EXTENSIONS, parse_document
from core.llm_adapter import LLMAdapter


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

    def index_files(
        self,
        files_with_roles: List[tuple[Path | str, str]],
        is_demo: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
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

            self.db.add_kb_document(
                filename=parsed.filename,
                source_path=str(parsed.path.resolve()),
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
            progress_cb(1, 2, "正在依權限過濾並檢索公司記憶庫…")

        hits, mode = self.retrieve(question, user_role=user_role, top_k=top_k)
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

        relevant = [h for h in hits if h.score >= max(0.18, self.score_threshold * 0.7)][:top_k]
        if progress_cb:
            progress_cb(2, 2, "正在彙整回答與來源引用…")

        if self.llm.is_live or self.llm._raw_caller is not None:
            context_blocks = "\n\n".join(
                f"{h.citation_tag}\n{h.content}" for h in relevant
            )
            sys_prompt = (
                "你是企業內部知識庫助手。你只能根據提供的『記憶庫片段』回答問題，嚴禁編造片段以外的數據或事實。"
                "回答必須使用繁體中文，並在每個關鍵結論後附上引用標記，格式嚴格為 [來源：檔名 #片段]。"
                "如果片段不足以回答問題，請明確回覆「目前記憶庫查無足夠資料」。"
            )
            usr_prompt = f"員工提問：{question}\n\n記憶庫片段：\n{context_blocks}"
            try:
                answer_text = self.llm.complete_text(sys_prompt, usr_prompt, max_tokens=800)
                if "[來源：" not in answer_text and "查無足夠資料" not in answer_text:
                    cites = " ".join(h.citation_tag for h in relevant[:2])
                    answer_text = f"{answer_text}\n\n引用來源：{cites}"
            except Exception:
                answer_text = self._extractive_answer(relevant)
        else:
            answer_text = self._extractive_answer(relevant)

        return KnowledgeAnswer(
            question=question,
            user_role=user_role,
            has_sufficient_evidence=True,
            answer=answer_text,
            citations=relevant,
            candidate_files=candidate_files,
            retrieval_mode=mode,
        )

    @staticmethod
    def _extractive_answer(chunks: List[RetrievedChunk]) -> str:
        lines = ["根據公司記憶庫檢索結果，整理重點如下："]
        for ch in chunks[:3]:
            snippet = re.sub(r"^#+\s*", "", ch.content, flags=re.MULTILINE)
            snippet = re.sub(r"\s+", " ", snippet).strip()
            if len(snippet) > 180:
                snippet = snippet[:180] + "…"
            lines.append(f"• {snippet} {ch.citation_tag}")
        return "\n".join(lines)
