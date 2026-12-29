from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, Comment
from docx import Document

from backend.db import Database


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes_with_retry(path: str, retries: int = 4, delay: float = 0.15) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            with open(path, "rb") as f:
                return f.read()
        except (PermissionError, OSError) as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(delay)
    raise last_err if last_err else OSError(f"Dosya okunamadı: {path}")


def read_text_utf8_fallback(path: str) -> str:
    raw = read_bytes_with_retry(path)
    for enc in ("utf-8-sig", "utf-8", "cp1254", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


CHAPTER_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"(?:ACT|BÖLÜM|BOLUM|PERDE|KISIM|SAHNE|CHAPTER|EPISODE|PROLOG|EPİLOG|EPILOG|AÇILIŞ|ACILIS)\b"
    r"|(?:[IVXLCDM]{1,6})\s*[\.\-—:]\s*\S+"
    r")",
    re.IGNORECASE,
)

TOC_HEADER_RE = re.compile(
    r"^\s*(?:İÇİNDEKİLER|ICINDEKILER|TABLE\s+OF\s+CONTENTS|CONTENTS)\s*:?\s*$",
    re.IGNORECASE,
)

TOC_PAGE_NUM_RE = re.compile(r"(?:\t\s*\d+\s*$|\.{3,}\s*\d+\s*$)")

ACT_DIVIDER_RE = re.compile(r"^\s*(?:ACT|PERDE|KISIM|PROLOG|EPİLOG|EPILOG)\b", re.IGNORECASE)

REF_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"#{1,6}\s+\S+"
    r"|---\s+.+?\s+---"
    r"|§\s*\d+"
    r"|\d+(?:\.\d+)+\s+\S+"
    r")",
)


def _get_style_name(paragraph) -> str:
    try:
        if paragraph.style and paragraph.style.name:
            return paragraph.style.name.casefold()
    except Exception:
        pass
    return ""


def _is_toc_style(style_name: str) -> bool:
    s = (style_name or "").casefold()
    return any(
        key in s
        for key in ("toc", "içindekiler", "icindekiler", "table of contents", "contents")
    )


def _is_explicit_heading_style(style_name: str) -> bool:
    if _is_toc_style(style_name):
        return False
    s = (style_name or "").casefold()
    return any(
        key in s
        for key in ("heading 1", "heading 2", "başlık 1", "başlık 2", "title", "konu başlığı")
    )


def _is_heading_1_style(style_name: str) -> bool:
    if _is_toc_style(style_name):
        return False
    s = (style_name or "").casefold()
    return "heading 1" in s or "başlık 1" in s


def _is_heading_2_style(style_name: str) -> bool:
    if _is_toc_style(style_name):
        return False
    s = (style_name or "").casefold()
    return "heading 2" in s or "başlık 2" in s


def _is_toc_header_text(text: str) -> bool:
    return bool(TOC_HEADER_RE.match((text or "").strip()))


def _is_toc_line_pattern(text: str) -> bool:
    return bool(TOC_PAGE_NUM_RE.search((text or "").strip()))


def _looks_like_body_prose(text: str, style_name: str) -> bool:
    if _is_explicit_heading_style(style_name) or _is_toc_style(style_name):
        return False
    t = (text or "").strip()
    if not t or _is_toc_header_text(t) or _is_toc_line_pattern(t):
        return False
    if len(t) > 140:
        return True
    if not CHAPTER_HEADING_RE.match(t) and len(t.split()) > 16:
        return True
    if not CHAPTER_HEADING_RE.match(t) and len(t) >= 55 and t.endswith((".", "!", "?", "…", "”", '"')):
        return True
    return False


def is_chapter_heading(paragraph) -> bool:
    text = (paragraph.text or "").strip()
    if not text or len(text) > 140:
        return False
    style_name = _get_style_name(paragraph)
    if _is_toc_style(style_name) or _is_toc_header_text(text) or _is_toc_line_pattern(text):
        return False

    if _is_explicit_heading_style(style_name):
        return True

    if CHAPTER_HEADING_RE.match(text):
        # Çok uzun anlatı cümlelerini yanlışlıkla başlık sayma
        if len(text.split()) <= 14 and not text.endswith((".", "!", "?", "…")):
            return True
    return False


def _is_heading_line_for_chunk(line: str) -> bool:
    t = line.strip()
    if not t or len(t) > 120:
        return False
    if REF_HEADING_RE.match(t):
        return True
    if CHAPTER_HEADING_RE.match(t) and not t.endswith((".", "!", "?", "…")):
        return True
    if len(t) <= 90 and len(t.split()) >= 2 and t == t.upper() and any(c.isalpha() for c in t):
        return True
    return False


def chunk_reference_text(
    text: str,
    target_chars: int = 1350,
    min_chars: int = 1100,
    max_chars: int = 1550,
) -> list[dict[str, Any]]:
    """Referans metnini başlık/paragraf sınırlarını koruyarak ~1.200–1.500 karakterlik parçalara böler."""
    if not text or not text.strip():
        return []

    raw_units = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not raw_units:
        return []

    # Tek başına max_chars'ı aşan satır/paragrafları cümle veya boşluk sınırından böl
    units: list[tuple[str, bool]] = []
    for u in raw_units:
        is_h = _is_heading_line_for_chunk(u)
        if not is_h and len(u) > max_chars:
            sentences = re.split(r"(?<=[.!?…])\s+", u)
            buf = ""
            for s in sentences:
                s = s.strip()
                if not s:
                    continue
                if len(s) > max_chars:
                    if buf:
                        units.append((buf, False))
                        buf = ""
                    pos = 0
                    while pos < len(s):
                        end = min(len(s), pos + target_chars)
                        if end < len(s):
                            sp = s.rfind(" ", pos + min(min_chars, 600), end)
                            if sp > pos:
                                end = sp
                        part = s[pos:end].strip()
                        if part:
                            units.append((part, False))
                        pos = end
                elif not buf:
                    buf = s
                elif len(buf) + 1 + len(s) <= max_chars:
                    buf = f"{buf} {s}"
                else:
                    units.append((buf, False))
                    buf = s
            if buf:
                units.append((buf, False))
        else:
            units.append((u, is_h))

    chunks: list[dict[str, Any]] = []
    current_heading = ""
    buf_lines: list[str] = []
    buf_len = 0
    buf_heading = ""

    def _flush() -> None:
        nonlocal buf_lines, buf_len, buf_heading
        if not buf_lines:
            return
        body = "\n".join(buf_lines).strip()
        if body:
            chunks.append(
                {
                    "chunk_index": len(chunks),
                    "heading": buf_heading,
                    "text": body,
                    "char_count": len(body),
                }
            )
        buf_lines = []
        buf_len = 0
        buf_heading = current_heading

    for unit_text, is_h in units:
        if is_h:
            if buf_lines and buf_len >= 450:
                _flush()
            current_heading = unit_text.lstrip("#").strip("- ").strip()
            if not buf_lines:
                buf_heading = current_heading
            elif buf_len + 1 + len(unit_text) > max_chars:
                _flush()
                buf_heading = current_heading
            buf_lines.append(unit_text)
            buf_len += len(unit_text) + (1 if len(buf_lines) > 1 else 0)
            continue

        if not buf_lines:
            buf_heading = current_heading

        added_len = len(unit_text) + (1 if buf_lines else 0)
        if buf_lines and buf_len + added_len > max_chars:
            _flush()
            buf_heading = current_heading
            added_len = len(unit_text)

        buf_lines.append(unit_text)
        buf_len += added_len

        if buf_len >= target_chars:
            _flush()

    if buf_lines:
        _flush()

    # Çok kısa kalan son parçayı aynı başlıklı önceki parçaya makul sınırda birleştir
    if len(chunks) >= 2 and chunks[-1]["char_count"] < 250:
        prev = chunks[-2]
        last = chunks[-1]
        if prev["heading"] == last["heading"] and prev["char_count"] + 1 + last["char_count"] <= max_chars + 250:
            merged = f"{prev['text']}\n{last['text']}"
            prev["text"] = merged
            prev["char_count"] = len(merged)
            chunks.pop()

    for idx, ch in enumerate(chunks):
        ch["chunk_index"] = idx
    return chunks


def _flatten_json_summary(data: Any, prefix: str = "", out: list[str] | None = None, limit: int = 80) -> list[str]:
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    if isinstance(data, dict):
        for k, v in data.items():
            if len(out) >= limit:
                break
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (dict, list)):
                _flatten_json_summary(v, key, out, limit)
            elif v not in (None, ""):
                val = str(v).strip()
                if len(val) <= 300:
                    out.append(f"{key}: {val}")
    elif isinstance(data, list):
        for i, item in enumerate(data[:20]):
            if len(out) >= limit:
                break
            _flatten_json_summary(item, f"{prefix}[{i}]", out, limit)
    elif data not in (None, ""):
        out.append(f"{prefix}: {str(data).strip()}")
    return out


def _extract_balanced_bracket(text: str, open_pos: int) -> str | None:
    """JSON uyumlu [...] bloğunu string ve escape karakterlerini gözeterek çıkarır."""
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != "[":
        return None
    depth = 0
    in_string = False
    escaped = False
    for i in range(open_pos, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[open_pos : i + 1]
    return None


_NON_CONTENT_KEY_TOKENS = (
    "url", "uri", "href", "src", "img", "image", "icon", "svg",
    "cls", "class", "style", "color", "bg", "width", "height",
    "hash", "uuid", "guid", "timestamp", "created_at", "updated_at",
)

_DATA_URI_PREFIXES = ("data:image", "data:audio", "data:font", "http://", "https://")


def _clean_scalar_value(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (str, int, float)):
        return None
    s = re.sub(r"\s+", " ", str(value)).strip()
    if not s or len(s) > 1500:
        return None
    low = s.casefold()
    if low.startswith(_DATA_URI_PREFIXES) or "data:image" in low:
        return None
    return s


def _format_record_item(item: Any) -> str | None:
    """Şemadan bağımsız olarak HTML içindeki gömülü JSON nesne/dizi kayıtlarını düz metne çevirir."""
    if isinstance(item, dict):
        parts: list[str] = []
        seen: set[str] = set()
        for raw_key, val in item.items():
            key_low = str(raw_key or "").casefold()
            if any(tok in key_low for tok in _NON_CONTENT_KEY_TOKENS):
                continue
            if key_low == "id" and (isinstance(val, (int, float)) or (isinstance(val, str) and len(val.strip()) <= 16)):
                continue
            if isinstance(val, list) and 0 < len(val) <= 8:
                scalars = [sc for el in val if (sc := _clean_scalar_value(el)) is not None]
                if not scalars:
                    continue
                cleaned = ", ".join(scalars)
            else:
                cleaned = _clean_scalar_value(val)
            if not cleaned:
                continue
            norm_key = cleaned.casefold()
            if norm_key in seen:
                continue
            seen.add(norm_key)
            parts.append(cleaned)
        if len(parts) >= 2 or (len(parts) == 1 and len(parts[0]) >= 15):
            return " | ".join(parts)
        return None

    if isinstance(item, list) and 2 <= len(item) <= 6:
        if all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in item):
            strs = [sc for x in item if (sc := _clean_scalar_value(x)) is not None]
            if strs and any(isinstance(x, str) and len(x.strip()) >= 12 for x in item):
                return " | ".join(strs)
    return None


def _extract_script_json_arrays(script_text: str) -> list[str]:
    """<script> içindeki değişkenlere atanmış JSON dizilerini şemadan bağımsız olarak okunabilir satırlara çevirir."""
    if not script_text:
        return []
    out_lines: list[str] = []
    seen_vars: set[str] = set()
    for m in re.finditer(r"(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\[", script_text):
        var_name = m.group(1)
        open_pos = m.end() - 1
        arr_text = _extract_balanced_bracket(script_text, open_pos)
        if not arr_text or len(arr_text) < 80:
            continue
        try:
            parsed = json.loads(arr_text)
        except Exception:
            continue
        if not isinstance(parsed, list) or not parsed:
            continue
        formatted: list[str] = []
        for item in parsed:
            line = _format_record_item(item)
            if line:
                formatted.append(line)
        if formatted:
            label = var_name if var_name not in seen_vars else f"{var_name}"
            seen_vars.add(var_name)
            out_lines.append("")
            out_lines.append(f"--- Gömülü Kayıtlar ({label}) ---")
            out_lines.extend(formatted)
    return out_lines


def clean_html_file(path: str) -> str:
    """HTML kaynağından gömülü JSON verilerini şemadan bağımsız kurtarır ve script/style/svg vb. gereksiz etiketleri temizler."""
    html = read_text_utf8_fallback(path)
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    # <script> etiketlerini silmeden önce gömülü JSON-LD ve JSON dizisi verilerini ayıkla
    json_summaries: list[str] = []
    script_records: list[str] = []
    for script in soup.find_all("script"):
        s_type = (script.get("type") or "").casefold()
        raw_script = (script.string or script.get_text() or "").strip()
        if not raw_script:
            continue
        if "json" in s_type:
            try:
                parsed = json.loads(raw_script)
                lines = _flatten_json_summary(parsed, limit=60)
                if lines:
                    json_summaries.extend(lines)
            except Exception:
                pass
        else:
            extracted = _extract_script_json_arrays(raw_script)
            if extracted:
                script_records.extend(extracted)

    # HTML yorumlarını sil
    for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
        comment.extract()

    # Gereksiz tüm etiketleri tamamen temizle
    for tag in soup.find_all(
        ["script", "style", "svg", "noscript", "nav", "footer", "header", "aside", "template", "iframe", "canvas", "form", "button"]
    ):
        tag.decompose()

    # Tabloları okunabilir düz satırlara dönüştür
    for table in soup.find_all("table"):
        table_lines: list[str] = []
        for tr in table.find_all("tr"):
            cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["th", "td"])]
            cells = [c for c in cells if c]
            if cells:
                table_lines.append(" | ".join(cells))
        replacement = "\n" + "\n".join(table_lines) + "\n" if table_lines else ""
        table.replace_with(soup.new_string(replacement))

    body = soup.body if soup.body else soup
    title_text = ""
    if soup.title and soup.title.string:
        title_text = re.sub(r"\s+", " ", soup.title.string).strip()

    raw_text = body.get_text("\n")
    cleaned_lines: list[str] = []
    if title_text:
        cleaned_lines.append(title_text)
    for line in raw_text.splitlines():
        norm = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        if norm:
            cleaned_lines.append(norm)

    if script_records:
        cleaned_lines.extend(script_records)

    if json_summaries:
        cleaned_lines.append("")
        cleaned_lines.append("--- Gömülü Veri Özeti ---")
        cleaned_lines.extend(json_summaries)

    return "\n".join(cleaned_lines).strip()


def read_docx_plain_text(path: str) -> str:
    data = read_bytes_with_retry(path)
    doc = Document(io.BytesIO(data))
    parts: list[str] = []
    for p in doc.paragraphs:
        t = (p.text or "").strip()
        if t:
            parts.append(t)
    for table in doc.tables:
        for row in table.rows:
            cells = [re.sub(r"\s+", " ", c.text).strip() for c in row.cells]
            cells = [c for c in cells if c]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts).strip()


def read_reference_file(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in (".html", ".htm"):
        return clean_html_file(path)
    if ext == ".docx":
        return read_docx_plain_text(path)
    return read_text_utf8_fallback(path).strip()


def _build_toc_masks(items: list[tuple[Any, str, str]]) -> tuple[list[bool], list[bool]]:
    """İÇİNDEKİLER / TOC bloklarını ve başlangıçtaki kapak/ön-madde satırlarını işaretler."""
    n = len(items)
    toc_mask = [False] * n
    front_matter_mask = [False] * n

    # Pass A: Açık TOC stilleri ve sekme/nokta sayfa numaralı satırlar
    for i, (_p, text, style) in enumerate(items):
        if _is_toc_style(style) or _is_toc_line_pattern(text):
            toc_mask[i] = True

    # Pass B: Açık İÇİNDEKİLER / TOC başlığı ile başlayan blok
    for i, (_p, text, _style) in enumerate(items):
        if not _is_toc_header_text(text):
            continue
        toc_mask[i] = True
        if i <= 20:
            for k in range(i):
                if not _is_explicit_heading_style(items[k][2]):
                    front_matter_mask[k] = True

        seen_toc_titles: set[str] = set()
        j = i + 1
        while j < n:
            p_j, text_j, style_j = items[j]
            if _is_explicit_heading_style(style_j):
                break
            if _looks_like_body_prose(text_j, style_j):
                break
            if is_chapter_heading(p_j) and j + 1 < n and _looks_like_body_prose(items[j + 1][1], items[j + 1][2]):
                break
            if (
                text_j.casefold() in seen_toc_titles
                and j + 2 < n
                and is_chapter_heading(items[j + 1][0])
                and _looks_like_body_prose(items[j + 2][1], items[j + 2][2])
            ):
                break
            toc_mask[j] = True
            seen_toc_titles.add(text_j.casefold())
            j += 1

    # Pass C: Başlıksız ardışık kısa bölüm listeleri (en az 4 ardışık kısa satır, >=%60 başlık kalıbı)
    idx = 0
    while idx < n:
        if toc_mask[idx] or _is_explicit_heading_style(items[idx][2]) or _looks_like_body_prose(items[idx][1], items[idx][2]):
            idx += 1
            continue
        run_start = idx
        while (
            idx < n
            and not toc_mask[idx]
            and not _is_explicit_heading_style(items[idx][2])
            and not _looks_like_body_prose(items[idx][1], items[idx][2])
            and len(items[idx][1]) <= 120
        ):
            idx += 1
        run_end = idx
        run_len = run_end - run_start
        if run_len >= 4:
            heading_hits = sum(
                1
                for k in range(run_start, run_end)
                if CHAPTER_HEADING_RE.match(items[k][1]) or _is_toc_line_pattern(items[k][1])
            )
            if heading_hits / run_len >= 0.6:
                mark_end = run_end
                if run_end < n and _looks_like_body_prose(items[run_end][1], items[run_end][2]):
                    # Son satır gerçek gövde başlığı olabilir; önceki ACT satırı varsa onu da koru
                    if mark_end - run_start >= 1 and is_chapter_heading(items[mark_end - 1][0]):
                        mark_end -= 1
                    if (
                        mark_end - run_start >= 1
                        and ACT_DIVIDER_RE.match(items[mark_end - 1][1])
                        and is_chapter_heading(items[mark_end][0])
                    ):
                        mark_end -= 1
                for k in range(run_start, mark_end):
                    toc_mask[k] = True

    return toc_mask, front_matter_mask


def index_working_docx(db: Database, path: str) -> dict[str, Any]:
    """Çalışma .docx dosyasını TOC bloklarını dışlayarak bölüm ve paragraf bazında SQLite + FTS5'e indeksler."""
    t0 = time.perf_counter()
    raw_bytes = read_bytes_with_retry(path)
    file_hash = sha256_bytes(raw_bytes)
    title = os.path.basename(path)

    doc = Document(io.BytesIO(raw_bytes))
    items: list[tuple[Any, str, str]] = []
    for p in doc.paragraphs:
        text = (p.text or "").strip()
        if not text:
            continue
        items.append((p, text, _get_style_name(p)))

    toc_mask, front_matter_mask = _build_toc_masks(items)

    # Gövdede en az bir gerçek bölüm başlığı var mı?
    has_real_heading = any(
        (not toc_mask[i]) and (not front_matter_mask[i]) and is_chapter_heading(items[i][0])
        for i in range(len(items))
    )

    chapters_raw: list[dict[str, Any]] = []
    paragraphs_data: list[dict[str, Any]] = []

    current_chapter_idx = -1
    current_chapter_title = ""
    current_chapter_paras: list[str] = []
    pending_act_prefix = ""
    cover_lines: list[str] = []
    para_index = 0

    def _flush_chapter() -> None:
        nonlocal current_chapter_idx
        if not current_chapter_paras:
            return
        joined = "\n".join(current_chapter_paras)
        chapters_raw.append(
            {
                "chapter_index": len(chapters_raw),
                "title": current_chapter_title or "Giriş",
                "chapter_hash": sha256_text(f"{current_chapter_title or 'Giriş'}\n{joined}"),
            }
        )

    for i, (p, text, style) in enumerate(items):
        if toc_mask[i]:
            continue

        if front_matter_mask[i] and has_real_heading:
            cover_lines.append(text)
            continue

        heading_here = is_chapter_heading(p) and not front_matter_mask[i]
        if heading_here:
            is_divider_candidate = _is_heading_1_style(style) or (
                not _is_heading_2_style(style) and bool(ACT_DIVIDER_RE.match(text))
            )
            # Önceki bölüm yalnızca tek başına bir ACT/Heading 1 ayırıcıysa gövde başlığıyla birleştir
            if (
                current_chapter_paras
                and len(current_chapter_paras) == 1
                and _is_divider_title(current_chapter_title, pending_act_prefix)
                and not is_divider_candidate
            ):
                pending_act_prefix = current_chapter_title
                current_chapter_title = (
                    text
                    if text.casefold().startswith(pending_act_prefix.casefold())
                    else f"{pending_act_prefix} — {text}"
                )
                current_chapter_paras = [pending_act_prefix, text]
                paragraphs_data.append(
                    {
                        "chapter_index": current_chapter_idx,
                        "para_index": para_index,
                        "text": text,
                        "text_hash": sha256_text(text),
                    }
                )
                para_index += 1
                continue

            if current_chapter_paras:
                _flush_chapter()

            if is_divider_candidate:
                pending_act_prefix = text
                current_chapter_title = text
            else:
                pending_act_prefix = ""
                current_chapter_title = text

            current_chapter_idx = len(chapters_raw)
            current_chapter_paras = [text]
            paragraphs_data.append(
                {
                    "chapter_index": current_chapter_idx,
                    "para_index": para_index,
                    "text": text,
                    "text_hash": sha256_text(text),
                }
            )
            para_index += 1
        else:
            if current_chapter_idx < 0:
                current_chapter_idx = 0
                current_chapter_title = "Giriş"
                current_chapter_paras = []
            current_chapter_paras.append(text)
            paragraphs_data.append(
                {
                    "chapter_index": current_chapter_idx,
                    "para_index": para_index,
                    "text": text,
                    "text_hash": sha256_text(text),
                }
            )
            para_index += 1

    if current_chapter_paras:
        _flush_chapter()
    elif not chapters_raw:
        if cover_lines:
            joined = "\n".join(cover_lines)
            chapters_raw.append(
                {
                    "chapter_index": 0,
                    "title": "Giriş",
                    "chapter_hash": sha256_text(f"Giriş\n{joined}"),
                }
            )
            for ln in cover_lines:
                paragraphs_data.append(
                    {
                        "chapter_index": 0,
                        "para_index": para_index,
                        "text": ln,
                        "text_hash": sha256_text(ln),
                    }
                )
                para_index += 1
        else:
            chapters_raw.append(
                {
                    "chapter_index": 0,
                    "title": "Giriş",
                    "chapter_hash": sha256_text("Giriş\n"),
                }
            )

    # Gövde hiç yoksa ve hiç başlık yoksa normal indeks tutarlılığını koru
    existing_doc = db.get_document_by_path(path)
    doc_id = db.upsert_document(
        path=path,
        doc_type="working",
        title=title,
        file_hash=file_hash,
        cleaned_text="",
        char_count=sum(len(p["text"]) for p in paragraphs_data),
    )

    diff = db.replace_chapters_and_paragraphs(doc_id, path, chapters_raw, paragraphs_data)
    changed_indices_set = set(diff["changed_para_indices"])

    # Değişen paragraflar için ±3 bağlam ve bölüm ses kartı oluştur
    chapter_map = {c["chapter_index"]: c for c in db.get_chapters(doc_id)}
    changed_paragraphs: list[dict[str, Any]] = []
    for i in sorted(changed_indices_set):
        if i < 0 or i >= len(paragraphs_data):
            continue
        p = paragraphs_data[i]
        before = [paragraphs_data[j]["text"] for j in range(max(0, i - 3), i)]
        after = [paragraphs_data[j]["text"] for j in range(i + 1, min(len(paragraphs_data), i + 4))]
        ch_info = chapter_map.get(p["chapter_index"], {})
        changed_paragraphs.append(
            {
                "para_index": p["para_index"],
                "text": p["text"],
                "text_hash": p["text_hash"],
                "context_before": before,
                "context_after": after,
                "chapter_title": ch_info.get("title", "Giriş"),
                "voice_notes": ch_info.get("voice_notes", ""),
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "doc_id": doc_id,
        "path": path,
        "title": title,
        "file_hash": file_hash,
        "was_existing": existing_doc is not None,
        "total_chapters": len(chapters_raw),
        "total_paragraphs": len(paragraphs_data),
        "changed_paragraphs": changed_paragraphs,
        "changed_paragraph_count": len(changed_paragraphs),
        "changed_chapters": diff["changed_chapters"],
        "chapters_needing_summary": diff.get("chapters_needing_summary", diff["changed_chapters"]),
        "changed_chapter_count": len(diff["changed_chapters"]),
        "toc_lines_skipped": sum(1 for x in toc_mask if x),
        "elapsed_ms": elapsed_ms,
    }


def _is_divider_title(title: str, pending_act_prefix: str) -> bool:
    if not title:
        return False
    return title == pending_act_prefix or bool(ACT_DIVIDER_RE.match(title))


def index_reference_file(db: Database, path: str, force: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    raw_bytes = read_bytes_with_retry(path)
    file_hash = sha256_bytes(raw_bytes)
    existing = db.get_document_by_path(path)
    if existing and not force and existing.get("file_hash") == file_hash and existing.get("cleaned_text"):
        existing_chunks = db.get_reference_chunk_count(existing["id"])
        if existing_chunks > 0:
            return {
                "doc_id": existing["id"],
                "path": path,
                "title": existing["title"],
                "file_hash": file_hash,
                "char_count": int(existing.get("char_count") or len(existing["cleaned_text"])),
                "chunk_count": existing_chunks,
                "reindexed": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

    cleaned = read_reference_file(path)
    title = os.path.basename(path)
    doc_id = db.upsert_document(
        path=path,
        doc_type="reference",
        title=title,
        file_hash=file_hash,
        cleaned_text=cleaned,
        char_count=len(cleaned),
    )
    chunks = chunk_reference_text(cleaned)
    chunk_count = db.replace_reference_chunks(doc_id, path, title, chunks)
    return {
        "doc_id": doc_id,
        "path": path,
        "title": title,
        "file_hash": file_hash,
        "char_count": len(cleaned),
        "chunk_count": chunk_count,
        "reindexed": True,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
