from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


TURKISH_STOPWORDS = {
    "acaba", "ama", "ancak", "artık", "asla", "aynı", "az", "bazı", "belki", "ben", "bende",
    "beni", "benim", "bile", "bir", "biraz", "birçok", "biri", "birkaç", "bize", "biz", "bizim",
    "bu", "buna", "bunda", "bundan", "bunu", "bunun", "burada", "böyle", "çok", "çünkü", "da",
    "daha", "dahi", "de", "defa", "değil", "diye", "eğer", "en", "fakat", "gibi", "göre", "halen",
    "hangi", "hani", "hem", "henüz", "hep", "hepsi", "her", "herhangi", "herkes", "hiç", "hiçbir",
    "için", "ile", "ise", "işte", "kadar", "kendi", "kendini", "kendisi", "ki", "kim", "kime",
    "kimi", "mı", "mi", "mu", "mü", "nasıl", "ne", "neden", "nerede", "nereye", "niçin", "niye",
    "o", "olan", "olarak", "oldu", "olduğu", "olduğunu", "olmadı", "olmaz", "olsa", "olsun", "olur",
    "ona", "onda", "ondan", "onlar", "onlara", "onu", "onun", "orada", "oysa", "öyle", "sadece",
    "sanki", "sen", "senden", "seni", "senin", "siz", "sizin", "sonra", "şayet", "şey", "şimdi",
    "şöyle", "şu", "şuna", "şunu", "tabi", "tamam", "tüm", "ve", "veya", "ya", "yani", "yine",
    "yok", "yoksa", "zaten", "zaman", "dedi", "söyledi", "baktı", "geldi", "gitti", "yaptı",
    # Kesme işareti bölünmesinden kalan tekil Türkçe çekim eki parçaları
    "daki", "deki", "taki", "teki", "nın", "nin", "nun", "nün", "den", "dan", "ten", "tan",
    "ler", "lar", "leri", "ları", "nden", "ndan", "nde", "nda", "yle", "yla",
}


def _tr_lower(text: str) -> str:
    return (text or "").replace("İ", "i").replace("I", "ı").lower()


def _fts_lower(text: str) -> str:
    """SQLite FTS5 unicode61 ile uyumlu küçük harf dönüşümü (Türkçe İ->i ve uluslararası I->i)."""
    return (text or "").replace("İ", "i").lower()


_TR_SUFFIXES_LONGEST = sorted(
    {
        "lerinden", "larından", "lerinde", "larında", "lerine", "larına", "lerini", "larını",
        "lerinin", "larının", "lerden", "lardan", "lerde", "larda", "lere", "lara", "leri", "ları",
        "inden", "ından", "unden", "ünden", "inde", "ında", "unde", "ünde",
        "ine", "ına", "une", "üne", "ini", "ını", "unu", "ünü", "inin", "ının", "unun", "ünün",
        "deki", "daki", "teki", "taki",
        "nden", "ndan", "nde", "nda", "nın", "nin", "nun", "nün",
        "den", "dan", "ten", "tan", "ler", "lar",
        "de", "da", "te", "ta", "in", "ın", "un", "ün", "im", "ım", "um", "üm",
        "si", "sı", "su", "sü", "ni", "nı", "nu", "nü", "yi", "yı", "yu", "yü",
        "ki", "i", "ı", "u", "ü", "e", "a",
    },
    key=len,
    reverse=True,
)

_TR_DEVOICE_MAP = {"b": "p", "c": "ç", "d": "t", "ğ": "k"}


def _turkish_stem(word: str, lower_fn=_tr_lower) -> str:
    """Genel amaçlı, alan bağımsız Türkçe çekim eki kırpıcı (minimum kök uzunluğu >= 3)."""
    stem = lower_fn(word).strip()
    if len(stem) <= 3:
        return stem
    for _ in range(4):
        stripped = False
        for suf in _TR_SUFFIXES_LONGEST:
            if not stem.endswith(suf):
                continue
            cand = stem[: -len(suf)]
            min_len = 4 if len(suf) == 1 else 3
            if len(cand) >= min_len:
                stem = cand
                stripped = True
                break
        if not stripped:
            break
    return stem


def _turkish_devoice_alt(stem: str) -> str | None:
    if len(stem) >= 4 and stem[-1] in _TR_DEVOICE_MAP:
        return stem[:-1] + _TR_DEVOICE_MAP[stem[-1]]
    return None


def _sanitize_fts_token(token: str) -> str:
    return re.sub(r'["\*\(\):]', "", _fts_lower(token)).strip()


def _build_fts_or_expr(terms: list[str], extra_variants: dict[str, set[str]] | None = None) -> str:
    """Türkçe çekim eklerine ve unicode61/ASCII 'I' uyumuna dayanıklı FTS5 OR sorgu ifadesi üretir."""
    clauses: list[str] = []
    seen: set[str] = set()

    def _add(clause: str) -> None:
        if clause and clause not in seen:
            seen.add(clause)
            clauses.append(clause)

    def _emit_token(tok: str) -> None:
        if len(tok) < 3 or tok in TURKISH_STOPWORDS:
            return
        _add(f'"{tok}"')
        stem = _sanitize_fts_token(_turkish_stem(tok, lower_fn=_fts_lower))
        if stem and stem != tok and stem not in TURKISH_STOPWORDS:
            if len(stem) >= 4:
                _add(f'"{stem}"*')
            elif len(stem) == 3:
                _add(f'"{stem}"')
            alt = _turkish_devoice_alt(stem)
            if alt and alt != stem and alt not in TURKISH_STOPWORDS:
                _add(f'"{alt}"*')
        elif len(tok) >= 5:
            _add(f'"{tok}"*')

    for raw in terms:
        tok = _sanitize_fts_token(raw)
        _emit_token(tok)
        if extra_variants:
            for alt_raw in extra_variants.get(tok, ()):
                alt_tok = _sanitize_fts_token(alt_raw)
                if alt_tok and alt_tok != tok:
                    _emit_token(alt_tok)
    return " OR ".join(clauses)


class Database:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT UNIQUE NOT NULL,
                    doc_type TEXT NOT NULL,
                    title TEXT,
                    file_hash TEXT,
                    last_indexed_at TEXT,
                    cleaned_text TEXT,
                    char_count INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS chapters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    chapter_index INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    chapter_hash TEXT NOT NULL,
                    live_summary TEXT DEFAULT '',
                    voice_notes TEXT DEFAULT '',
                    summary_hash TEXT DEFAULT '',
                    updated_at TEXT,
                    UNIQUE(doc_id, chapter_index),
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS paragraphs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    chapter_id INTEGER,
                    para_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    updated_at TEXT,
                    UNIQUE(doc_id, para_index),
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                    FOREIGN KEY(chapter_id) REFERENCES chapters(id) ON DELETE SET NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS paragraphs_fts USING fts5(
                    text,
                    doc_path UNINDEXED,
                    chapter_title UNINDEXED,
                    para_index UNINDEXED,
                    doc_id UNINDEXED,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS reference_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    heading TEXT DEFAULT '',
                    text TEXT NOT NULL,
                    char_count INTEGER DEFAULT 0,
                    UNIQUE(doc_id, chunk_index),
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS reference_chunks_fts USING fts5(
                    heading,
                    text,
                    doc_path UNINDEXED,
                    doc_title UNINDEXED,
                    chunk_index UNINDEXED,
                    doc_id UNINDEXED,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS ignored_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    paragraph_hash TEXT NOT NULL,
                    alert_signature TEXT NOT NULL,
                    quote TEXT,
                    category TEXT,
                    created_at TEXT,
                    UNIQUE(paragraph_hash, alert_signature)
                );

                CREATE TABLE IF NOT EXISTS check_cache (
                    text_hash TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    alerts_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS token_usage (
                    usage_date TEXT PRIMARY KEY,
                    input_tokens INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    call_count INTEGER DEFAULT 0
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_document_by_path(self, path: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM documents WHERE path = ?", (path,)).fetchone()
            return dict(row) if row else None

    def get_documents(self, doc_type: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if doc_type:
                rows = self._conn.execute(
                    "SELECT * FROM documents WHERE doc_type = ? ORDER BY path", (doc_type,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM documents ORDER BY doc_type, path").fetchall()
            return [dict(r) for r in rows]

    def upsert_document(
        self,
        path: str,
        doc_type: str,
        title: str,
        file_hash: str,
        cleaned_text: str = "",
        char_count: int = 0,
    ) -> int:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO documents (path, doc_type, title, file_hash, last_indexed_at, cleaned_text, char_count)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    doc_type = excluded.doc_type,
                    title = excluded.title,
                    file_hash = excluded.file_hash,
                    last_indexed_at = excluded.last_indexed_at,
                    cleaned_text = excluded.cleaned_text,
                    char_count = excluded.char_count
                """,
                (path, doc_type, title, file_hash, now, cleaned_text, char_count),
            )
            row = self._conn.execute("SELECT id FROM documents WHERE path = ?", (path,)).fetchone()
            self._conn.commit()
            return int(row["id"])

    def delete_document_by_path(self, path: str) -> None:
        with self._lock:
            row = self._conn.execute("SELECT id FROM documents WHERE path = ?", (path,)).fetchone()
            if row:
                doc_id = int(row["id"])
                self._conn.execute("DELETE FROM paragraphs_fts WHERE doc_id = ?", (doc_id,))
                self._conn.execute("DELETE FROM reference_chunks_fts WHERE doc_id = ?", (doc_id,))
                self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
                self._conn.commit()

    def get_chapters(self, doc_id: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if doc_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM chapters WHERE doc_id = ? ORDER BY chapter_index", (doc_id,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT c.*, d.path AS doc_path, d.title AS doc_title
                    FROM chapters c
                    JOIN documents d ON d.id = c.doc_id
                    ORDER BY d.path, c.chapter_index
                    """
                ).fetchall()
            return [dict(r) for r in rows]

    def get_paragraphs(self, doc_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT p.*, c.title AS chapter_title, c.chapter_index
                FROM paragraphs p
                LEFT JOIN chapters c ON c.id = p.chapter_id
                WHERE p.doc_id = ?
                ORDER BY p.para_index
                """,
                (doc_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_chapter_paragraphs(self, chapter_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM paragraphs WHERE chapter_id = ? ORDER BY para_index",
                (chapter_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def find_chapter_for_text(
        self,
        doc_id: int,
        target_text: str,
        context_before: list[str] | None = None,
        context_after: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Hedef metin veya hemen komşu bağlam paragrafından ilgili bölümü ve ses kartını bulur (salt okunur)."""
        import hashlib

        def _sha(s: str) -> str:
            return hashlib.sha256(s.encode("utf-8")).hexdigest()

        candidates: list[str] = []
        t = (target_text or "").strip()
        if t:
            candidates.append(t)
        if context_before:
            for item in reversed(context_before):
                s = (item or "").strip()
                if s:
                    candidates.append(s)
                    break
        if context_after:
            for item in context_after:
                s = (item or "").strip()
                if s:
                    candidates.append(s)
                    break

        with self._lock:
            # 1) Birebir hash eşleşmesi (önce hedef, sonra en yakın komşu bağlam)
            for idx, cand in enumerate(candidates):
                row = self._conn.execute(
                    """
                    SELECT c.id AS chapter_id, c.chapter_index, c.title, c.voice_notes
                    FROM paragraphs p
                    JOIN chapters c ON c.id = p.chapter_id
                    WHERE p.doc_id = ? AND p.text_hash = ?
                    LIMIT 1
                    """,
                    (doc_id, _sha(cand)),
                ).fetchone()
                if row:
                    return {
                        "chapter_id": int(row["chapter_id"]),
                        "chapter_index": int(row["chapter_index"]),
                        "title": row["title"] or "",
                        "voice_notes": row["voice_notes"] or "",
                    }
                # Hedef metin bir paragrafın alt parçasıysa (ör. seçili cümle) alt-dizge eşleşmesi dene
                if idx == 0 and len(cand) >= 15:
                    sub_row = self._conn.execute(
                        """
                        SELECT c.id AS chapter_id, c.chapter_index, c.title, c.voice_notes
                        FROM paragraphs p
                        JOIN chapters c ON c.id = p.chapter_id
                        WHERE p.doc_id = ? AND p.text LIKE ?
                        LIMIT 1
                        """,
                        (doc_id, f"%{cand}%"),
                    ).fetchone()
                    if sub_row:
                        return {
                            "chapter_id": int(sub_row["chapter_id"]),
                            "chapter_index": int(sub_row["chapter_index"]),
                            "title": sub_row["title"] or "",
                            "voice_notes": sub_row["voice_notes"] or "",
                        }
        return None

    def find_chapter_for_scene(
        self,
        doc_id: int,
        scene_text: str,
        chapter_title: str = "",
    ) -> dict[str, Any] | None:
        """Sahne metninden veya bölüm başlığından ilgili bölümü (chapter_index dahil) bulur."""
        import hashlib

        def _sha(s: str) -> str:
            return hashlib.sha256(s.encode("utf-8")).hexdigest()

        title_norm = _tr_lower((chapter_title or "").strip())
        with self._lock:
            if title_norm:
                ch_rows = self._conn.execute(
                    "SELECT id AS chapter_id, chapter_index, title, voice_notes FROM chapters WHERE doc_id = ? ORDER BY chapter_index",
                    (doc_id,),
                ).fetchall()
                for r in ch_rows:
                    if _tr_lower((r["title"] or "").strip()) == title_norm:
                        return {
                            "chapter_id": int(r["chapter_id"]),
                            "chapter_index": int(r["chapter_index"]),
                            "title": r["title"] or "",
                            "voice_notes": r["voice_notes"] or "",
                        }
                for r in ch_rows:
                    rt = _tr_lower((r["title"] or "").strip())
                    if rt and (title_norm in rt or rt in title_norm):
                        return {
                            "chapter_id": int(r["chapter_id"]),
                            "chapter_index": int(r["chapter_index"]),
                            "title": r["title"] or "",
                            "voice_notes": r["voice_notes"] or "",
                        }

            lines = [ln.strip() for ln in (scene_text or "").splitlines() if len(ln.strip()) >= 12]
            if not lines:
                return None

            # Önce orta ve uzun satırları dene (tekil düzenlenmiş satır konum tespitini bozmasın)
            mid = len(lines) // 2
            ordered_lines = sorted(
                range(len(lines)),
                key=lambda i: (abs(i - mid), -len(lines[i])),
            )
            candidates = [lines[i] for i in ordered_lines[:10]]
            for cand in candidates:
                row = self._conn.execute(
                    """
                    SELECT c.id AS chapter_id, c.chapter_index, c.title, c.voice_notes
                    FROM paragraphs p
                    JOIN chapters c ON c.id = p.chapter_id
                    WHERE p.doc_id = ? AND p.text_hash = ?
                    LIMIT 1
                    """,
                    (doc_id, _sha(cand)),
                ).fetchone()
                if row:
                    return {
                        "chapter_id": int(row["chapter_id"]),
                        "chapter_index": int(row["chapter_index"]),
                        "title": row["title"] or "",
                        "voice_notes": row["voice_notes"] or "",
                    }
            for cand in candidates:
                if len(cand) < 20:
                    continue
                sub_row = self._conn.execute(
                    """
                    SELECT c.id AS chapter_id, c.chapter_index, c.title, c.voice_notes
                    FROM paragraphs p
                    JOIN chapters c ON c.id = p.chapter_id
                    WHERE p.doc_id = ? AND p.text LIKE ?
                    LIMIT 1
                    """,
                    (doc_id, f"%{cand}%"),
                ).fetchone()
                if sub_row:
                    return {
                        "chapter_id": int(sub_row["chapter_id"]),
                        "chapter_index": int(sub_row["chapter_index"]),
                        "title": sub_row["title"] or "",
                        "voice_notes": sub_row["voice_notes"] or "",
                    }
        return None

    def get_prior_voice_notes(
        self, doc_id: int, before_chapter_index: int, limit: int = 2
    ) -> str:
        """Hafıza güncellemesi sırasında ses kartı zehirlenmesini önlemek için önceki bölümlerin yerleşik ses notlarını döndürür."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT title, voice_notes
                FROM chapters
                WHERE doc_id = ? AND chapter_index < ? AND TRIM(COALESCE(voice_notes, '')) != ''
                ORDER BY chapter_index DESC
                LIMIT ?
                """,
                (doc_id, int(before_chapter_index), max(1, int(limit))),
            ).fetchall()
        if not rows:
            return ""
        parts = [f"[{r['title']}]\n{(r['voice_notes'] or '').strip()}" for r in reversed(rows)]
        return "\n\n".join(parts)

    def replace_chapters_and_paragraphs(
        self,
        doc_id: int,
        doc_path: str,
        chapters_data: list[dict[str, Any]],
        paragraphs_data: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Önceki bölüm özetlerini hash eşleştiği sürece koruyarak atomik güncelleme yapar."""
        now = _now_iso()
        with self._lock:
            old_chapters = {
                int(r["chapter_index"]): dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM chapters WHERE doc_id = ?", (doc_id,)
                ).fetchall()
            }
            old_paragraphs = {
                int(r["para_index"]): dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM paragraphs WHERE doc_id = ?", (doc_id,)
                ).fetchall()
            }

            # Aynı başlık+hash ile yeri kaymış bölümlerin özetlerini de kurtarabilmek için
            old_by_hash = {c["chapter_hash"]: c for c in old_chapters.values()}

            chapter_id_map: dict[int, int] = {}
            changed_chapters: list[dict[str, Any]] = []
            chapters_needing_summary: list[dict[str, Any]] = []

            kept_indices = set()
            for ch in chapters_data:
                idx = int(ch["chapter_index"])
                title = ch["title"]
                ch_hash = ch["chapter_hash"]
                kept_indices.add(idx)

                prev = old_chapters.get(idx)
                reuse = prev if (prev and prev["chapter_hash"] == ch_hash) else old_by_hash.get(ch_hash)
                if reuse:
                    live_summary = reuse.get("live_summary") or ""
                    voice_notes = reuse.get("voice_notes") or ""
                    summary_hash = reuse.get("summary_hash") or ""
                else:
                    live_summary = ""
                    voice_notes = ""
                    summary_hash = ""

                self._conn.execute(
                    """
                    INSERT INTO chapters (
                        doc_id, chapter_index, title, chapter_hash,
                        live_summary, voice_notes, summary_hash, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(doc_id, chapter_index) DO UPDATE SET
                        title = excluded.title,
                        chapter_hash = excluded.chapter_hash,
                        live_summary = excluded.live_summary,
                        voice_notes = excluded.voice_notes,
                        summary_hash = excluded.summary_hash,
                        updated_at = excluded.updated_at
                    """,
                    (doc_id, idx, title, ch_hash, live_summary, voice_notes, summary_hash, now),
                )
                row = self._conn.execute(
                    "SELECT id FROM chapters WHERE doc_id = ? AND chapter_index = ?",
                    (doc_id, idx),
                ).fetchone()
                ch_id = int(row["id"])
                chapter_id_map[idx] = ch_id

                ch_info = {
                    "chapter_id": ch_id,
                    "chapter_index": idx,
                    "title": title,
                    "chapter_hash": ch_hash,
                    "live_summary": live_summary,
                    "voice_notes": voice_notes,
                }
                if not prev or prev["chapter_hash"] != ch_hash:
                    changed_chapters.append(ch_info)
                if summary_hash != ch_hash:
                    chapters_needing_summary.append(ch_info)

            # Silinen bölümleri temizle
            if kept_indices:
                placeholders = ",".join("?" for _ in kept_indices)
                self._conn.execute(
                    f"DELETE FROM chapters WHERE doc_id = ? AND chapter_index NOT IN ({placeholders})",
                    (doc_id, *sorted(kept_indices)),
                )
            else:
                self._conn.execute("DELETE FROM chapters WHERE doc_id = ?", (doc_id,))

            # Paragrafları yenile ve sadece hash'i değişen/yeni olanları belirle
            changed_para_indices: list[int] = []
            for p in paragraphs_data:
                p_idx = int(p["para_index"])
                old_p = old_paragraphs.get(p_idx)
                if not old_p or old_p["text_hash"] != p["text_hash"]:
                    changed_para_indices.append(p_idx)

            self._conn.execute("DELETE FROM paragraphs WHERE doc_id = ?", (doc_id,))
            para_rows = [
                (
                    doc_id,
                    chapter_id_map.get(int(p["chapter_index"])),
                    int(p["para_index"]),
                    p["text"],
                    p["text_hash"],
                    now,
                )
                for p in paragraphs_data
            ]
            if para_rows:
                self._conn.executemany(
                    """
                    INSERT INTO paragraphs (doc_id, chapter_id, para_index, text, text_hash, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    para_rows,
                )

            self._sync_document_fts_locked(doc_id, doc_path)
            self._conn.commit()

            return {
                "changed_chapter_ids": [c["chapter_id"] for c in changed_chapters],
                "changed_chapters": changed_chapters,
                "chapters_needing_summary": chapters_needing_summary,
                "changed_para_indices": changed_para_indices,
                "chapter_id_map": chapter_id_map,
            }

    def _sync_document_fts_locked(self, doc_id: int, doc_path: str) -> None:
        self._conn.execute("DELETE FROM paragraphs_fts WHERE doc_id = ?", (doc_id,))
        rows = self._conn.execute(
            """
            SELECT p.text, p.para_index, COALESCE(c.title, '') AS chapter_title
            FROM paragraphs p
            LEFT JOIN chapters c ON c.id = p.chapter_id
            WHERE p.doc_id = ?
            ORDER BY p.para_index
            """,
            (doc_id,),
        ).fetchall()
        fts_rows = [
            (r["text"], doc_path, r["chapter_title"], int(r["para_index"]), doc_id)
            for r in rows
            if r["text"] and r["text"].strip()
        ]
        if fts_rows:
            self._conn.executemany(
                """
                INSERT INTO paragraphs_fts (text, doc_path, chapter_title, para_index, doc_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                fts_rows,
            )

    def sync_document_fts(self, doc_id: int, doc_path: str) -> None:
        with self._lock:
            self._sync_document_fts_locked(doc_id, doc_path)
            self._conn.commit()

    def update_chapter_memory(
        self, chapter_id: int, chapter_hash: str, live_summary: str, voice_notes: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE chapters
                SET live_summary = ?, voice_notes = ?, summary_hash = ?, updated_at = ?
                WHERE id = ?
                """,
                (live_summary.strip(), voice_notes.strip(), chapter_hash, _now_iso(), chapter_id),
            )
            self._conn.commit()

    def get_chapters_needing_summary(self, doc_id: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if doc_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM chapters
                    WHERE doc_id = ? AND (summary_hash != chapter_hash OR summary_hash IS NULL OR summary_hash = '')
                    ORDER BY chapter_index
                    """,
                    (doc_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM chapters
                    WHERE summary_hash != chapter_hash OR summary_hash IS NULL OR summary_hash = ''
                    ORDER BY doc_id, chapter_index
                    """
                ).fetchall()
            return [dict(r) for r in rows]

    def _resolve_doc_id_by_path(self, path: str | None) -> int | None:
        if not path:
            return None
        target_key = os.path.normcase(os.path.abspath(os.path.normpath(path)))
        with self._lock:
            rows = self._conn.execute("SELECT id, path FROM documents").fetchall()
        for r in rows:
            if os.path.normcase(os.path.abspath(os.path.normpath(r["path"]))) == target_key:
                return int(r["id"])
        return None

    def get_all_chapter_summaries(
        self, active_doc_path: str | None = None, only_active_doc: bool = False
    ) -> list[dict[str, Any]]:
        active_doc_id = self._resolve_doc_id_by_path(active_doc_path) if active_doc_path else None
        with self._lock:
            if only_active_doc and active_doc_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT c.doc_id, c.chapter_index, c.title, c.live_summary, c.voice_notes,
                           d.path AS doc_path, d.title AS doc_title
                    FROM chapters c
                    JOIN documents d ON d.id = c.doc_id
                    WHERE c.doc_id = ?
                    ORDER BY c.chapter_index
                    """,
                    (active_doc_id,),
                ).fetchall()
            elif active_doc_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT c.doc_id, c.chapter_index, c.title, c.live_summary, c.voice_notes,
                           d.path AS doc_path, d.title AS doc_title
                    FROM chapters c
                    JOIN documents d ON d.id = c.doc_id
                    ORDER BY CASE WHEN c.doc_id = ? THEN 0 ELSE 1 END, d.path, c.chapter_index
                    """,
                    (active_doc_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT c.doc_id, c.chapter_index, c.title, c.live_summary, c.voice_notes,
                           d.path AS doc_path, d.title AS doc_title
                    FROM chapters c
                    JOIN documents d ON d.id = c.doc_id
                    ORDER BY d.path, c.chapter_index
                    """
                ).fetchall()
            return [dict(r) for r in rows]

    def replace_reference_chunks(
        self,
        doc_id: int,
        doc_path: str,
        doc_title: str,
        chunks: list[dict[str, Any]],
    ) -> int:
        """Referans kaynağın parçalarını (chunks) hem ilişkisel tabloda hem FTS5 indeksinde atomik yeniler."""
        with self._lock:
            self._conn.execute("DELETE FROM reference_chunks WHERE doc_id = ?", (doc_id,))
            self._conn.execute("DELETE FROM reference_chunks_fts WHERE doc_id = ?", (doc_id,))
            rel_rows = []
            fts_rows = []
            for idx, ch in enumerate(chunks):
                text = (ch.get("text") or "").strip()
                if not text:
                    continue
                heading = (ch.get("heading") or "").strip()
                c_idx = int(ch.get("chunk_index", idx))
                char_count = int(ch.get("char_count", len(text)))
                rel_rows.append((doc_id, c_idx, heading, text, char_count))
                fts_rows.append((heading, text, doc_path, doc_title, c_idx, doc_id))

            if rel_rows:
                self._conn.executemany(
                    """
                    INSERT INTO reference_chunks (doc_id, chunk_index, heading, text, char_count)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    rel_rows,
                )
            if fts_rows:
                self._conn.executemany(
                    """
                    INSERT INTO reference_chunks_fts (heading, text, doc_path, doc_title, chunk_index, doc_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    fts_rows,
                )
            self._conn.commit()
            return len(rel_rows)

    def get_reference_chunk_count(self, doc_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM reference_chunks WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def _extract_fts_keywords_split(
        self, text: str, max_keywords: int = 24
    ) -> tuple[list[str], list[str]]:
        """Genel metin istatistiğiyle (tüm_terimler, varlık_adayları) listelerini üretir."""
        if not text or not text.strip():
            return [], []

        freq: dict[str, int] = {}
        has_lower: dict[str, bool] = {}
        mid_cap: dict[str, bool] = {}
        any_cap: dict[str, bool] = {}
        all_caps: dict[str, bool] = {}

        sent_breaks = set(".!?…:\n“\"‘'")
        for m in re.finditer(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]+", text):
            tok = m.group(0)
            low = _fts_lower(tok)
            if len(low) < 3 or low in TURKISH_STOPWORDS or low.isdigit():
                continue

            start = m.start()
            # Token'dan hemen önceki boşluk dışı karakteri bul (cümle başı ayrımı için)
            prev_ch = ""
            j = start - 1
            while j >= 0 and text[j].isspace():
                if text[j] == "\n":
                    prev_ch = "\n"
                    break
                j -= 1
            if not prev_ch and j >= 0:
                prev_ch = text[j]

            is_cap = tok[0].isupper()
            is_upper_word = len(tok) >= 2 and tok.isupper() and any(ch.isalpha() for ch in tok)
            is_mid_cap = is_cap and start > 0 and prev_ch not in sent_breaks

            freq[low] = freq.get(low, 0) + 1
            if tok.islower():
                has_lower[low] = True
            if is_cap:
                any_cap[low] = True
            if is_mid_cap:
                mid_cap[low] = True
            if is_upper_word:
                all_caps[low] = True

        if not freq:
            return [], []

        entity_candidates: list[str] = []
        general_scores: dict[str, float] = {}
        for low, cnt in freq.items():
            sub_tf = 1.0 + math.log2(cnt)
            is_strong_ent = mid_cap.get(low, False) or all_caps.get(low, False)
            is_cap_only = any_cap.get(low, False) and not has_lower.get(low, False) and len(low) >= 4
            if is_strong_ent or is_cap_only:
                entity_candidates.append(low)
            score = sub_tf + (0.8 if len(low) >= 6 else 0.0) + (1.5 if is_strong_ent else (0.8 if is_cap_only else 0.0))
            general_scores[low] = score

        # Varlık adaylarını sık tekrarlı + tekil/nadir özel ad dengesiyle sırala
        frequent_ents = sorted(
            [e for e in entity_candidates if freq[e] >= 2],
            key=lambda t: (
                -(1 if (mid_cap.get(t, False) or all_caps.get(t, False)) else 0),
                -min(freq[t], 3),
                -len(t),
                t,
            ),
        )
        rare_ents = sorted(
            [e for e in entity_candidates if freq[e] == 1],
            key=lambda t: (
                -(1 if (mid_cap.get(t, False) or all_caps.get(t, False)) else 0),
                -len(t),
                t,
            ),
        )

        entity_quota = max(6, max_keywords // 2)
        selected_entities: list[str] = []
        seen: set[str] = set()

        def _push_ent(term: str) -> None:
            safe = _sanitize_fts_token(term)
            if safe and safe not in seen:
                seen.add(safe)
                selected_entities.append(safe)

        # Varlık kotasının en az yarısını tekil/nadir adaylara, kalanını sık geçenlere dengeli ayır
        if len(entity_candidates) <= entity_quota:
            for e in frequent_ents + rare_ents:
                _push_ent(e)
        else:
            freq_share = entity_quota - (entity_quota // 2)
            for e in frequent_ents[:freq_share]:
                _push_ent(e)
            for e in rare_ents:
                if len(selected_entities) >= entity_quota:
                    break
                _push_ent(e)
            for e in frequent_ents[freq_share:]:
                if len(selected_entities) >= entity_quota:
                    break
                _push_ent(e)

        selected_all: list[str] = list(selected_entities)
        all_seen: set[str] = set(selected_entities)
        for term, _ in sorted(general_scores.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0])):
            if len(selected_all) >= max_keywords:
                break
            safe = _sanitize_fts_token(term)
            if safe and safe not in all_seen:
                all_seen.add(safe)
                selected_all.append(safe)

        return selected_all, selected_entities

    def _extract_fts_keywords(self, text: str, max_keywords: int = 20) -> list[str]:
        all_terms, _ = self._extract_fts_keywords_split(text, max_keywords=max_keywords)
        return all_terms

    def search_reference_chunks(
        self,
        scene_text: str,
        enabled_doc_paths: list[str],
        total_char_budget: int = 22000,
        min_per_doc: int = 2,
        max_per_doc: int = 8,
    ) -> list[dict[str, Any]]:
        """Yalnızca tikli referans kaynakların chunk'larında Türkçe ek-dayanıklı FTS5 araması ve varlık kapsamı uygular."""
        if not enabled_doc_paths or total_char_budget <= 0:
            return []

        wanted_keys = {os.path.normcase(os.path.abspath(os.path.normpath(p))) for p in enabled_doc_paths if p}
        if not wanted_keys:
            return []

        with self._lock:
            ref_docs = self._conn.execute(
                "SELECT id, path, title FROM documents WHERE doc_type = 'reference' ORDER BY title, path"
            ).fetchall()

        matched_docs = [
            dict(d)
            for d in ref_docs
            if os.path.normcase(os.path.abspath(os.path.normpath(d["path"]))) in wanted_keys
        ]
        if not matched_docs:
            return []

        safe_terms, entity_terms = self._extract_fts_keywords_split(scene_text, max_keywords=32)
        extra_variants: dict[str, set[str]] = {}
        for tok in re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]+", scene_text or ""):
            if "I" in tok:
                k = _sanitize_fts_token(tok)
                v = re.sub(r'["\*\(\):]', "", _tr_lower(tok)).strip()
                if k and v and v != k:
                    extra_variants.setdefault(k, set()).add(v)
        match_expr = _build_fts_or_expr(safe_terms, extra_variants=extra_variants)

        per_doc_hits: dict[int, list[dict[str, Any]]] = {}
        with self._lock:
            for d in matched_docs:
                doc_id = int(d["id"])
                rows: list[sqlite3.Row] = []
                if match_expr:
                    try:
                        rows = self._conn.execute(
                            """
                            SELECT heading, text, doc_path, doc_title, chunk_index, doc_id,
                                   bm25(reference_chunks_fts) AS rank
                            FROM reference_chunks_fts
                            WHERE reference_chunks_fts MATCH ? AND doc_id = ?
                            ORDER BY rank
                            LIMIT ?
                            """,
                            (match_expr, doc_id, max_per_doc),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        rows = []
                if not rows and not match_expr:
                    raw_rows = self._conn.execute(
                        """
                        SELECT heading, text, chunk_index, doc_id
                        FROM reference_chunks
                        WHERE doc_id = ?
                        ORDER BY chunk_index
                        LIMIT ?
                        """,
                        (doc_id, min_per_doc),
                    ).fetchall()
                    hits = [
                        {
                            "doc_id": doc_id,
                            "doc_path": d["path"],
                            "doc_title": d["title"] or os.path.basename(d["path"]),
                            "title": d["title"] or os.path.basename(d["path"]),
                            "chunk_index": int(r["chunk_index"]),
                            "heading": r["heading"] or "",
                            "text": (r["text"] or "").strip(),
                            "score": 0.0,
                            "entity_boost": False,
                        }
                        for r in raw_rows
                        if (r["text"] or "").strip()
                    ]
                else:
                    hits = [
                        {
                            "doc_id": doc_id,
                            "doc_path": r["doc_path"] or d["path"],
                            "doc_title": r["doc_title"] or d["title"] or os.path.basename(d["path"]),
                            "title": r["doc_title"] or d["title"] or os.path.basename(d["path"]),
                            "chunk_index": int(r["chunk_index"]),
                            "heading": r["heading"] or "",
                            "text": (r["text"] or "").strip(),
                            "score": float(r["rank"]) if r["rank"] is not None else 0.0,
                            "entity_boost": False,
                        }
                        for r in rows
                        if (r["text"] or "").strip()
                    ]

                # Varlık kapsamı (entity-coverage) geçişi: İlk sonuçlarda temsil edilmeyen önemli özel adlar için ek chunk getir
                if entity_terms:
                    existing_chunk_ids = {h["chunk_index"] for h in hits}
                    covered_blob = _fts_lower(
                        "\n".join(f"{h['heading']} {h['text']}" for h in hits)
                    )
                    boost_added = 0
                    for ent in entity_terms[:10]:
                        if boost_added >= 4:
                            break
                        ent_low = _fts_lower(ent)
                        ent_stem = _turkish_stem(ent_low, lower_fn=_fts_lower)
                        if ent_low in covered_blob or (len(ent_stem) >= 4 and ent_stem in covered_blob):
                            continue
                        ent_expr = _build_fts_or_expr([ent], extra_variants=extra_variants)
                        if not ent_expr:
                            continue
                        try:
                            erow = self._conn.execute(
                                """
                                SELECT heading, text, doc_path, doc_title, chunk_index, doc_id,
                                       bm25(reference_chunks_fts) AS rank
                                FROM reference_chunks_fts
                                WHERE reference_chunks_fts MATCH ? AND doc_id = ?
                                ORDER BY rank
                                LIMIT 1
                                """,
                                (ent_expr, doc_id),
                            ).fetchone()
                        except sqlite3.OperationalError:
                            erow = None
                        if erow and int(erow["chunk_index"]) not in existing_chunk_ids:
                            txt = (erow["text"] or "").strip()
                            if txt:
                                c_idx = int(erow["chunk_index"])
                                existing_chunk_ids.add(c_idx)
                                covered_blob += f"\n{_fts_lower((erow['heading'] or '') + ' ' + txt)}"
                                hits.append(
                                    {
                                        "doc_id": doc_id,
                                        "doc_path": erow["doc_path"] or d["path"],
                                        "doc_title": erow["doc_title"] or d["title"] or os.path.basename(d["path"]),
                                        "title": erow["doc_title"] or d["title"] or os.path.basename(d["path"]),
                                        "chunk_index": c_idx,
                                        "heading": erow["heading"] or "",
                                        "text": txt,
                                        "score": float(erow["rank"]) if erow["rank"] is not None else 0.0,
                                        "entity_boost": True,
                                    }
                                )
                                boost_added += 1

                if hits:
                    per_doc_hits[doc_id] = hits

        if not per_doc_hits:
            return []

        selected: list[dict[str, Any]] = []
        selected_keys: set[tuple[int, int]] = set()
        selected_per_doc: dict[int, int] = {}
        used_chars = 0

        # 1. Geçiş (Adil taban - round-robin): Her eşleşen kaynaktan en az 1–2 parça al
        ordered_doc_ids = [int(d["id"]) for d in matched_docs if int(d["id"]) in per_doc_hits]
        for rank_idx in range(max(0, min_per_doc)):
            for doc_id in ordered_doc_ids:
                hits = per_doc_hits[doc_id]
                if rank_idx >= len(hits):
                    continue
                item = hits[rank_idx]
                key = (doc_id, item["chunk_index"])
                if key in selected_keys:
                    continue
                txt = item["text"]
                remaining = total_char_budget - used_chars
                if remaining <= 0:
                    continue
                if len(txt) <= remaining:
                    selected.append(item)
                    selected_keys.add(key)
                    selected_per_doc[doc_id] = selected_per_doc.get(doc_id, 0) + 1
                    used_chars += len(txt)
                elif selected_per_doc.get(doc_id, 0) == 0 and remaining >= 400:
                    truncated = dict(item)
                    truncated["text"] = txt[:remaining].rstrip() + "..."
                    selected.append(truncated)
                    selected_keys.add(key)
                    selected_per_doc[doc_id] = 1
                    used_chars += len(truncated["text"])

        # 1.5. Geçiş (Varlık kapsamı): İlk sonuçlarda temsil edilmeyen önemli varlıkların chunk'larını öncele
        boost_lists = {
            doc_id: [it for it in hits if it.get("entity_boost") and (doc_id, it["chunk_index"]) not in selected_keys]
            for doc_id, hits in per_doc_hits.items()
        }
        max_boost = max((len(v) for v in boost_lists.values()), default=0)
        for b_idx in range(max_boost):
            for doc_id in ordered_doc_ids:
                bl = boost_lists.get(doc_id) or []
                if b_idx >= len(bl):
                    continue
                item = bl[b_idx]
                txt_len = len(item["text"])
                if used_chars + txt_len > total_char_budget:
                    continue
                selected.append(item)
                selected_keys.add((doc_id, item["chunk_index"]))
                used_chars += txt_len

        # 2. Geçiş (Global BM25 doldurma): Kalan bütçeyi en yüksek alaka skorlu chunk'larla doldur
        leftovers: list[dict[str, Any]] = []
        for doc_id, hits in per_doc_hits.items():
            for item in hits:
                key = (doc_id, item["chunk_index"])
                if key not in selected_keys:
                    leftovers.append(item)
        leftovers.sort(key=lambda x: (x["score"], x["doc_title"], x["chunk_index"]))

        for item in leftovers:
            txt_len = len(item["text"])
            if used_chars + txt_len > total_char_budget:
                continue
            selected.append(item)
            selected_keys.add((item["doc_id"], item["chunk_index"]))
            used_chars += txt_len

        selected.sort(key=lambda x: (x["doc_title"], x["chunk_index"]))
        return selected

    def search_relevant_paragraphs(
        self,
        scene_text: str,
        limit: int = 8,
        doc_path: str | None = None,
        max_chapter_index: int | None = None,
    ) -> list[dict[str, Any]]:
        """Sahnedeki karakter/mekân/anahtar terimlerle FTS5 üzerinden en alakalı eski paragrafları bulur."""
        safe_terms, _ = self._extract_fts_keywords_split(scene_text, max_keywords=24)
        if not safe_terms:
            return []

        extra_variants: dict[str, set[str]] = {}
        for tok in re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]+", scene_text or ""):
            if "I" in tok:
                k = _sanitize_fts_token(tok)
                v = re.sub(r'["\*\(\):]', "", _tr_lower(tok)).strip()
                if k and v and v != k:
                    extra_variants.setdefault(k, set()).add(v)
        match_expr = _build_fts_or_expr(safe_terms, extra_variants=extra_variants)
        if not match_expr:
            return []
        normalized_scene = _tr_lower(re.sub(r"\s+", " ", scene_text).strip())
        filter_doc_id = self._resolve_doc_id_by_path(doc_path) if doc_path else None
        fetch_limit = max(limit * 6, 48) if max_chapter_index is not None else max(limit * 3, 24)

        with self._lock:
            title_rows = self._conn.execute("SELECT id, title FROM documents").fetchall()
            doc_title_map = {int(r["id"]): (r["title"] or "") for r in title_rows}
            try:
                if filter_doc_id is not None:
                    rows = self._conn.execute(
                        """
                        SELECT text, doc_path, chapter_title, para_index, doc_id, bm25(paragraphs_fts) AS rank
                        FROM paragraphs_fts
                        WHERE paragraphs_fts MATCH ? AND doc_id = ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (match_expr, filter_doc_id, fetch_limit),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT text, doc_path, chapter_title, para_index, doc_id, bm25(paragraphs_fts) AS rank
                        FROM paragraphs_fts
                        WHERE paragraphs_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (match_expr, fetch_limit),
                    ).fetchall()
            except sqlite3.OperationalError:
                return []

            chap_idx_map: dict[tuple[int, int], int] = {}
            if rows:
                doc_ids = sorted({int(r["doc_id"]) for r in rows if r["doc_id"] is not None})
                if doc_ids:
                    ph = ",".join("?" for _ in doc_ids)
                    ci_rows = self._conn.execute(
                        f"""
                        SELECT p.doc_id, p.para_index, c.chapter_index
                        FROM paragraphs p
                        LEFT JOIN chapters c ON c.id = p.chapter_id
                        WHERE p.doc_id IN ({ph})
                        """,
                        tuple(doc_ids),
                    ).fetchall()
                    for cr in ci_rows:
                        if cr["chapter_index"] is not None:
                            chap_idx_map[(int(cr["doc_id"]), int(cr["para_index"]))] = int(cr["chapter_index"])

        results: list[dict[str, Any]] = []
        seen_texts: set[str] = set()
        for r in rows:
            txt = (r["text"] or "").strip()
            norm = _tr_lower(re.sub(r"\s+", " ", txt))
            if not txt or norm in seen_texts:
                continue
            d_id = int(r["doc_id"]) if r["doc_id"] is not None else -1
            p_idx = int(r["para_index"])
            ch_idx = chap_idx_map.get((d_id, p_idx))
            # Kronoloji güvenliği: İncelenen bölümden sonraki paragrafları geçmiş gerçek gibi sunma
            if (
                max_chapter_index is not None
                and filter_doc_id is not None
                and d_id == filter_doc_id
                and ch_idx is not None
                and ch_idx > max_chapter_index
            ):
                continue
            # İncelenen sahnenin kendisiyle birebir örtüşenleri hariç tut
            if len(norm) >= 25 and norm in normalized_scene:
                continue
            seen_texts.add(norm)
            d_path = r["doc_path"] or ""
            results.append(
                {
                    "text": txt,
                    "doc_id": d_id,
                    "doc_path": d_path,
                    "doc_title": doc_title_map.get(d_id) or os.path.basename(d_path),
                    "chapter_title": r["chapter_title"],
                    "chapter_index": ch_idx,
                    "para_index": p_idx,
                    "score": float(r["rank"]) if r["rank"] is not None else 0.0,
                }
            )
            if len(results) >= limit:
                break
        return results

    def add_ignored_alert(
        self, paragraph_hash: str, signature: str, quote: str = "", category: str = ""
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO ignored_alerts (paragraph_hash, alert_signature, quote, category, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (paragraph_hash, signature, quote, category, _now_iso()),
            )
            self._conn.commit()

    def is_alert_ignored(self, paragraph_hash: str, signature: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM ignored_alerts WHERE paragraph_hash = ? AND alert_signature = ?",
                (paragraph_hash, signature),
            ).fetchone()
            return row is not None

    def filter_ignored(self, paragraph_hash: str, alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not alerts:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT alert_signature FROM ignored_alerts WHERE paragraph_hash = ?",
                (paragraph_hash,),
            ).fetchall()
            ignored = {r["alert_signature"] for r in rows}
        return [a for a in alerts if a.get("signature") not in ignored]

    def clear_ignored_alerts(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ignored_alerts")
            self._conn.commit()
            return int(cur.rowcount or 0)

    def get_cached_check(self, text_hash: str) -> list[dict[str, Any]] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT alerts_json FROM check_cache WHERE text_hash = ?", (text_hash,)
            ).fetchone()
            if not row:
                return None
            try:
                data = json.loads(row["alerts_json"])
                return data if isinstance(data, list) else None
            except Exception:
                return None

    def set_cached_check(self, text_hash: str, mode: str, alerts: list[dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO check_cache (text_hash, mode, alerts_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(text_hash) DO UPDATE SET
                    mode = excluded.mode,
                    alerts_json = excluded.alerts_json,
                    updated_at = excluded.updated_at
                """,
                (text_hash, mode, json.dumps(alerts, ensure_ascii=False), _now_iso()),
            )
            self._conn.commit()

    def record_token_usage(self, input_tokens: int, output_tokens: int) -> dict[str, Any]:
        today = date.today().isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO token_usage (usage_date, input_tokens, output_tokens, call_count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(usage_date) DO UPDATE SET
                    input_tokens = input_tokens + excluded.input_tokens,
                    output_tokens = output_tokens + excluded.output_tokens,
                    call_count = call_count + 1
                """,
                (today, max(0, int(input_tokens)), max(0, int(output_tokens))),
            )
            self._conn.commit()
        return self.get_today_token_usage()

    def get_today_token_usage(self) -> dict[str, Any]:
        today = date.today().isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT usage_date, input_tokens, output_tokens, call_count FROM token_usage WHERE usage_date = ?",
                (today,),
            ).fetchone()
        if not row:
            return {"date": today, "input_tokens": 0, "output_tokens": 0, "call_count": 0}
        return {
            "date": row["usage_date"],
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
            "call_count": int(row["call_count"]),
        }
