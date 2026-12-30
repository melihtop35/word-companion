from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.config_store import ConfigStore, normalize_path
from backend.db import Database
from backend.indexer import (
    CHAPTER_HEADING_RE,
    index_reference_file,
    index_working_docx,
    read_reference_file,
    sha256_text,
)
from backend.llm_gemini import GeminiClient
from backend.llm_local import LocalLLMClient
from backend.prompts import QUICK_CHECK_CACHE_VERSION, build_quick_cache_key
from backend.watcher import DocxWatcher


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", encoding="utf-8")

# .env içindeki SSL_CERT_FILE uvicorn'un kendi localhost.crt dosyasıdır;
# outbound HTTPS (Google AI Studio) çağrılarının CA doğrulamasını bozmaması için saklayıp certifi'ye döndür.
SERVER_SSL_CERT_FILE = os.getenv("SSL_CERT_FILE", "").strip()
SERVER_SSL_KEY_FILE = os.getenv("SSL_KEY_FILE", "").strip()
if SERVER_SSL_CERT_FILE and (
    SERVER_SSL_CERT_FILE.casefold().endswith("localhost.crt")
    or ".office-addin-dev-certs" in SERVER_SSL_CERT_FILE.casefold()
):
    try:
        import certifi

        os.environ["SSL_CERT_FILE"] = certifi.where()
    except Exception:
        os.environ.pop("SSL_CERT_FILE", None)

WORD_ADDIN_DIR = BASE_DIR / "word_addin"
CONFIG_PATH = BASE_DIR / "config.json"
DB_PATH = BASE_DIR / "editor_companion.db"

_DIVIDER_RE = re.compile(r"^[\s\*\-•·=—_~]+$")


def _quick_cache_key(
    text: str,
    context_before: list[str] | None = None,
    context_after: list[str] | None = None,
    chapter_title: str = "",
    voice_notes: str = "",
) -> str:
    return build_quick_cache_key(
        target_text=text,
        context_before=context_before,
        context_after=context_after,
        chapter_title=chapter_title,
        voice_notes=voice_notes,
    )


def _is_checkable_paragraph(text: str, is_manual: bool = False) -> bool:
    t = (text or "").strip()
    if not t or _DIVIDER_RE.match(t):
        return False
    words = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü]+", t)
    if is_manual:
        return len(t) >= 8 and len(words) >= 2
    if len(t) < 15 or len(words) < 3:
        return False
    if CHAPTER_HEADING_RE.match(t) and len(words) <= 12 and not t.endswith((".", "!", "?", "…", "”", '"')):
        return False
    if len(t) <= 80 and t == t.upper() and not t.endswith((".", "!", "?", "…")):
        return False
    return True

DEFAULT_LLAMA_URL = os.getenv("LLAMA_SERVER_URL", "http://127.0.0.1:8080").strip()
DEFAULT_LLAMA_MODEL = os.getenv("LLAMA_MODEL_NAME", "gemma-4-12b").strip()
DEFAULT_GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-neon").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

config_store = ConfigStore(
    CONFIG_PATH,
    default_llama_url=DEFAULT_LLAMA_URL,
    default_gemini_model=DEFAULT_GEMINI_MODEL,
)
db = Database(DB_PATH)
local_llm = LocalLLMClient(
    base_url=config_store.get_settings().get("llama_url", DEFAULT_LLAMA_URL),
    model_name=DEFAULT_LLAMA_MODEL,
)
gemini_llm = GeminiClient(
    api_key=GEMINI_API_KEY,
    default_model=config_store.get_settings().get("gemini_model", DEFAULT_GEMINI_MODEL),
)


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self._connections:
            return
        dead: list[WebSocket] = []
        payload = json.dumps(message, ensure_ascii=False)
        for ws in list(self._connections):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)


ws_manager = ConnectionManager()
app_state: dict[str, Any] = {
    "index_state": "Güncel",
    "last_index_info": None,
    "loop": None,
    "gemini_models": [],
}


# --- Pydantic Şemaları ---
class FilePathRequest(BaseModel):
    path: str = Field(..., min_length=1)
    set_active: bool = True


class ReferenceAddRequest(BaseModel):
    path: str = Field(..., min_length=1)
    enabled: bool = True


class ReferenceToggleRequest(BaseModel):
    path: str = Field(..., min_length=1)
    enabled: bool


class BrowseRequest(BaseModel):
    kind: str = "working"  # "working" | "reference"


class QuickCheckRequest(BaseModel):
    target_text: str = ""
    context_before: list[str] = Field(default_factory=list)
    context_after: list[str] = Field(default_factory=list)
    chapter_title: str = ""
    force: bool = False


class DeepCheckRequest(BaseModel):
    scene_text: str = Field(..., min_length=1)
    chapter_title: str = ""
    model: str | None = None


class IgnoreAlertRequest(BaseModel):
    paragraph_hash: str
    signature: str
    quote: str = ""
    category: str = ""


class SettingsPatchRequest(BaseModel):
    auto_ctrl_s: bool | None = None
    auto_idle_8s: bool | None = None
    idle_seconds: int | None = None
    gemini_model: str | None = None
    llama_url: str | None = None
    deep_check_max_context_chars: int | None = None


async def _set_index_state(state: str, detail: dict[str, Any] | None = None) -> None:
    app_state["index_state"] = state
    if detail is not None:
        app_state["last_index_info"] = detail
    await ws_manager.broadcast(
        {
            "type": "status",
            "index_state": state,
            "last_index_info": app_state["last_index_info"],
            "today_usage": db.get_today_token_usage(),
        }
    )


def _refresh_watcher() -> None:
    paths = [item["path"] for item in config_store.get_working_files()]
    watcher.update_watched_files(paths)


async def _refresh_changed_chapter_memories(doc_id: int, changed_chapters: list[dict[str, Any]]) -> None:
    if not changed_chapters:
        return
    health = await local_llm.check_health()
    if not health.get("online"):
        return
    for ch in sorted(changed_chapters, key=lambda c: int(c.get("chapter_index", 0))):
        ch_id = ch["chapter_id"]
        paras = db.get_chapter_paragraphs(ch_id)
        chapter_text = "\n".join(p["text"] for p in paras if p.get("text"))
        if not chapter_text.strip():
            continue
        prior_voice = db.get_prior_voice_notes(doc_id, int(ch.get("chapter_index", 0)), limit=2)
        result = await local_llm.update_chapter_memory(
            ch["title"], chapter_text, prior_voice_notes=prior_voice
        )
        if result is not None:
            db.update_chapter_memory(
                ch_id,
                ch["chapter_hash"],
                result.get("summary", ""),
                result.get("voice_notes", ""),
            )


async def _handle_docx_saved_async(path: str) -> None:
    if not os.path.isfile(path):
        return
    await _set_index_state("Güncelleniyor...")
    try:
        result = await asyncio.to_thread(index_working_docx, db, path)
        await ws_manager.broadcast(
            {
                "type": "index_updated",
                "file": path,
                "elapsed_ms": result["elapsed_ms"],
                "changed_paragraph_count": result["changed_paragraph_count"],
                "changed_chapter_count": result["changed_chapter_count"],
                "total_chapters": result["total_chapters"],
                "total_paragraphs": result["total_paragraphs"],
            }
        )

        settings = config_store.get_settings()
        if settings.get("auto_ctrl_s", True) and result["changed_paragraphs"]:
            # Çok büyük toplu yapıştırmalarda arayüzü kilitlememek için kontrol edilebilir ilk 6 değişen paragrafı tara
            checkable_paras = [
                p for p in result["changed_paragraphs"] if _is_checkable_paragraph(p["text"], is_manual=False)
            ][:6]
            collected_alerts: list[dict[str, Any]] = []
            errors: list[str] = []
            for p in checkable_paras:
                cache_key = _quick_cache_key(
                    p["text"],
                    context_before=p["context_before"],
                    context_after=p["context_after"],
                    chapter_title=p["chapter_title"],
                    voice_notes=p["voice_notes"],
                )
                cached = db.get_cached_check(cache_key)
                if cached is not None:
                    raw_alerts = cached
                else:
                    res = await local_llm.run_quick_check(
                        target_text=p["text"],
                        context_before=p["context_before"],
                        context_after=p["context_after"],
                        chapter_title=p["chapter_title"],
                        voice_notes=p["voice_notes"],
                    )
                    if not res["ok"]:
                        if res.get("error"):
                            errors.append(res["error"])
                        break
                    raw_alerts = res["alerts"]
                    db.set_cached_check(cache_key, "quick", raw_alerts)
                filtered = db.filter_ignored(p["text_hash"], raw_alerts)
                for a in filtered:
                    a["paragraph_hash"] = p["text_hash"]
                    a["para_index"] = p["para_index"]
                    a["chapter_title"] = p["chapter_title"]
                    a["source"] = "ctrl_s"
                    collected_alerts.append(a)

            await ws_manager.broadcast(
                {
                    "type": "alerts",
                    "mode": "ctrl_s",
                    "file": path,
                    "alerts": collected_alerts,
                    "error": errors[0] if errors else None,
                    "checked_paragraphs": len(checkable_paras),
                }
            )

        # Değişen / özeti eksik bölümlerin canlı özet ve karakter ses kartını arka planda sessizce yenile
        if result.get("chapters_needing_summary"):
            asyncio.create_task(
                _refresh_changed_chapter_memories(result["doc_id"], result["chapters_needing_summary"])
            )
        await _set_index_state(
            "Güncel",
            {
                "file": path,
                "elapsed_ms": result["elapsed_ms"],
                "changed_paragraphs": result["changed_paragraph_count"],
                "changed_chapters": result["changed_chapter_count"],
            },
        )
    except Exception as exc:
        await _set_index_state("Güncel", {"error": str(exc)})


def _on_watchdog_save(path: str) -> None:
    loop: asyncio.AbstractEventLoop | None = app_state.get("loop")
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(_handle_docx_saved_async(path), loop)


watcher = DocxWatcher(on_file_saved=_on_watchdog_save, debounce_ms=800)


async def _initial_index_all() -> None:
    working = config_store.get_working_files()
    refs = config_store.get_reference_sources()
    if not working and not refs:
        return
    await _set_index_state("Güncelleniyor...")
    for item in working:
        if os.path.isfile(item["path"]):
            try:
                res = await asyncio.to_thread(index_working_docx, db, item["path"])
                if res["changed_chapters"]:
                    asyncio.create_task(
                        _refresh_changed_chapter_memories(res["doc_id"], res["changed_chapters"])
                    )
            except Exception:
                pass
    for ref in refs:
        if os.path.isfile(ref["path"]):
            try:
                await asyncio.to_thread(index_reference_file, db, ref["path"], False)
            except Exception:
                pass
    await _set_index_state("Güncel")


@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()
    app_state["loop"] = loop

    def _quiet_winerror_10054(ev_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        exc = context.get("exception")
        handle_repr = repr(context.get("handle", ""))
        if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
            return
        if "_call_connection_lost" in handle_repr and isinstance(exc, OSError):
            return
        ev_loop.default_exception_handler(context)

    loop.set_exception_handler(_quiet_winerror_10054)

    watcher.start()
    _refresh_watcher()
    asyncio.create_task(_initial_index_all())
    # Başlangıçta Gemini model listesini sessizce çek (API anahtarı varsa)
    if gemini_llm.is_configured:
        async def _prefetch_models():
            current_pref = config_store.get_settings().get("gemini_model")
            info = await gemini_llm.list_models(current_pref)
            app_state["gemini_models"] = info.get("models", [])
            selected = info.get("selected_model")
            if (
                info.get("source") == "google_ai_studio"
                and selected
                and (not current_pref or current_pref not in info.get("models", []))
            ):
                config_store.update_settings({"gemini_model": selected})

        asyncio.create_task(_prefetch_models())
    yield
    watcher.stop()
    db.close()


app = FastAPI(title="Word Editor Companion", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _enrich_working_files() -> list[dict[str, Any]]:
    docs_by_path = {d["path"]: d for d in db.get_documents("working")}
    out: list[dict[str, Any]] = []
    active = config_store.get_active_file()
    for f in config_store.get_working_files():
        norm = normalize_path(f["path"])
        doc = docs_by_path.get(norm)
        chap_count = len(db.get_chapters(doc["id"])) if doc else 0
        para_count = len(db.get_paragraphs(doc["id"])) if doc else 0
        out.append(
            {
                **f,
                "exists": os.path.isfile(norm),
                "is_active": bool(active and os.path.normcase(active) == os.path.normcase(norm)),
                "chapters": chap_count,
                "paragraphs": para_count,
                "last_indexed_at": doc.get("last_indexed_at") if doc else None,
            }
        )
    return out


def _enrich_references() -> list[dict[str, Any]]:
    docs_by_path = {d["path"]: d for d in db.get_documents("reference")}
    out: list[dict[str, Any]] = []
    for r in config_store.get_reference_sources():
        norm = normalize_path(r["path"])
        doc = docs_by_path.get(norm)
        out.append(
            {
                **r,
                "exists": os.path.isfile(norm),
                "char_count": int(doc.get("char_count") or 0) if doc else 0,
                "chunk_count": db.get_reference_chunk_count(doc["id"]) if doc else 0,
                "last_indexed_at": doc.get("last_indexed_at") if doc else None,
            }
        )
    return out


# --- REST API ---
@app.get("/api/health")
async def api_health():
    llama = await local_llm.check_health()
    return {
        "status": "ok",
        "llama": llama,
        "index_state": app_state["index_state"],
        "gemini_configured": gemini_llm.is_configured,
        "gemini_model": config_store.get_settings().get("gemini_model", DEFAULT_GEMINI_MODEL),
        "today_usage": db.get_today_token_usage(),
    }


@app.get("/api/state")
async def api_state():
    llama = await local_llm.check_health()
    return {
        "working_files": _enrich_working_files(),
        "active_file": config_store.get_active_file(),
        "reference_sources": _enrich_references(),
        "settings": config_store.get_settings(),
        "index_state": app_state["index_state"],
        "last_index_info": app_state["last_index_info"],
        "llama": llama,
        "gemini_configured": gemini_llm.is_configured,
        "today_usage": db.get_today_token_usage(),
        "chapter_count": len(db.get_chapters()),
    }


@app.post("/api/browse-file")
async def api_browse_file(req: BrowseRequest):
    """Windows yerel dosya seçici penceresini güvenli alt süreçte (tkinter) açar."""
    if req.kind == "reference":
        script = (
            "import json, sys, tkinter as tk\n"
            "from tkinter import filedialog\n"
            "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
            "path = filedialog.askopenfilename("
            "title='Referans Kaynak Seç', "
            "filetypes=[('Desteklenen', '*.docx *.md *.html *.htm *.txt'), ('Tüm Dosyalar', '*.*')])\n"
            "root.destroy()\n"
            "sys.stdout.buffer.write(json.dumps({'path': path or ''}, ensure_ascii=False).encode('utf-8'))\n"
        )
    else:
        script = (
            "import json, sys, tkinter as tk\n"
            "from tkinter import filedialog\n"
            "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
            "path = filedialog.askopenfilename("
            "title='Word Çalışma Dosyası Seç (.docx)', "
            "filetypes=[('Word Belgesi', '*.docx'), ('Tüm Dosyalar', '*.*')])\n"
            "root.destroy()\n"
            "sys.stdout.buffer.write(json.dumps({'path': path or ''}, ensure_ascii=False).encode('utf-8'))\n"
        )

    def _run_dialog() -> str:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", errors="replace") or "Dosya seçici açılamadı")
        data = json.loads(proc.stdout.decode("utf-8"))
        return str(data.get("path") or "")

    try:
        selected = await asyncio.to_thread(_run_dialog)
        return {"cancelled": not bool(selected), "path": selected}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/working-files")
async def api_add_working_file(req: FilePathRequest):
    norm = normalize_path(req.path)
    if not os.path.isfile(norm):
        raise HTTPException(status_code=404, detail=f"Dosya bulunamadı: {norm}")
    if not norm.casefold().endswith(".docx"):
        raise HTTPException(status_code=400, detail="Çalışma dosyası .docx uzantılı olmalıdır.")

    entry = config_store.add_working_file(norm, set_active=req.set_active)
    _refresh_watcher()
    await _set_index_state("Güncelleniyor...")
    try:
        index_res = await asyncio.to_thread(index_working_docx, db, norm)
        if index_res["changed_chapters"]:
            asyncio.create_task(
                _refresh_changed_chapter_memories(index_res["doc_id"], index_res["changed_chapters"])
            )
    finally:
        await _set_index_state("Güncel")

    return {
        "file": entry,
        "index": {
            "total_chapters": index_res["total_chapters"],
            "total_paragraphs": index_res["total_paragraphs"],
            "changed_paragraph_count": index_res["changed_paragraph_count"],
            "changed_chapter_count": index_res["changed_chapter_count"],
            "elapsed_ms": index_res["elapsed_ms"],
        },
        "working_files": _enrich_working_files(),
        "active_file": config_store.get_active_file(),
    }


@app.delete("/api/working-files")
async def api_remove_working_file(path: str = Query(..., min_length=1)):
    norm = normalize_path(path)
    removed = config_store.remove_working_file(norm)
    db.delete_document_by_path(norm)
    _refresh_watcher()
    return {
        "removed": removed,
        "working_files": _enrich_working_files(),
        "active_file": config_store.get_active_file(),
    }


@app.put("/api/working-files/active")
async def api_set_active_file(req: FilePathRequest):
    active = config_store.set_active_file(req.path)
    if not active:
        raise HTTPException(status_code=404, detail="Dosya çalışma listesinde bulunamadı.")
    return {
        "active_file": active,
        "working_files": _enrich_working_files(),
    }


@app.post("/api/references")
async def api_add_reference(req: ReferenceAddRequest):
    norm = normalize_path(req.path)
    if not os.path.isfile(norm):
        raise HTTPException(status_code=404, detail=f"Dosya bulunamadı: {norm}")
    ext = Path(norm).suffix.lower()
    if ext not in (".docx", ".md", ".html", ".htm", ".txt"):
        raise HTTPException(status_code=400, detail="Desteklenen uzantılar: .docx, .md, .html, .txt")

    entry = config_store.add_reference_source(norm, enabled=req.enabled)
    await _set_index_state("Güncelleniyor...")
    try:
        idx = await asyncio.to_thread(index_reference_file, db, norm, True)
    finally:
        await _set_index_state("Güncel")

    return {
        "reference": entry,
        "index": idx,
        "reference_sources": _enrich_references(),
    }


@app.delete("/api/references")
async def api_remove_reference(path: str = Query(..., min_length=1)):
    norm = normalize_path(path)
    removed = config_store.remove_reference_source(norm)
    db.delete_document_by_path(norm)
    return {
        "removed": removed,
        "reference_sources": _enrich_references(),
    }


@app.patch("/api/references/toggle")
async def api_toggle_reference(req: ReferenceToggleRequest):
    updated = config_store.toggle_reference_source(req.path, req.enabled)
    if not updated:
        raise HTTPException(status_code=404, detail="Referans kaynak bulunamadı.")
    return {
        "reference": updated,
        "reference_sources": _enrich_references(),
    }


@app.post("/api/index/reindex")
async def api_reindex_all():
    await _set_index_state("Güncelleniyor...")
    working_results = []
    ref_results = []
    try:
        for item in config_store.get_working_files():
            if os.path.isfile(item["path"]):
                res = await asyncio.to_thread(index_working_docx, db, item["path"])
                working_results.append(
                    {
                        "path": item["path"],
                        "total_chapters": res["total_chapters"],
                        "total_paragraphs": res["total_paragraphs"],
                        "changed_paragraph_count": res["changed_paragraph_count"],
                        "changed_chapter_count": res["changed_chapter_count"],
                        "elapsed_ms": res["elapsed_ms"],
                    }
                )
        for ref in config_store.get_reference_sources():
            if os.path.isfile(ref["path"]):
                res = await asyncio.to_thread(index_reference_file, db, ref["path"], True)
                ref_results.append(
                    {
                        "path": ref["path"],
                        "char_count": res["char_count"],
                        "elapsed_ms": res["elapsed_ms"],
                    }
                )
    finally:
        await _set_index_state("Güncel")
    return {"working": working_results, "references": ref_results}


@app.post("/api/check/quick")
async def api_check_quick(req: QuickCheckRequest):
    target = (req.target_text or "").strip()
    if not target or not _is_checkable_paragraph(target, is_manual=True):
        return {"ok": True, "cached": False, "paragraph_hash": "", "alerts": [], "error": None}

    p_hash = sha256_text(target)

    # Aktif dosyanın yalnızca eşleşen bölümüne ait ses kartını önce bul (cache anahtarına dahil edilir)
    chapter_title = (req.chapter_title or "").strip()
    voice_notes = ""
    active = config_store.get_active_file()
    if active:
        doc = db.get_document_by_path(active)
        if doc:
            if chapter_title:
                chapters = db.get_chapters(doc["id"])
                match = next(
                    (c for c in chapters if chapter_title.casefold() in c["title"].casefold()),
                    None,
                )
                if match:
                    chapter_title = match.get("title") or chapter_title
                    voice_notes = match.get("voice_notes") or ""
            else:
                located = db.find_chapter_for_text(
                    doc["id"], target, req.context_before, req.context_after
                )
                if located:
                    chapter_title = located.get("title") or ""
                    voice_notes = located.get("voice_notes") or ""

    cache_key = _quick_cache_key(
        target,
        context_before=req.context_before,
        context_after=req.context_after,
        chapter_title=chapter_title,
        voice_notes=voice_notes,
    )
    if not req.force:
        cached = db.get_cached_check(cache_key)
        if cached is not None:
            filtered = db.filter_ignored(p_hash, cached)
            for a in filtered:
                a["paragraph_hash"] = p_hash
                a["source"] = "quick"
            return {
                "ok": True,
                "cached": True,
                "paragraph_hash": p_hash,
                "alerts": filtered,
                "error": None,
            }

    result = await local_llm.run_quick_check(
        target_text=target,
        context_before=req.context_before,
        context_after=req.context_after,
        chapter_title=chapter_title,
        voice_notes=voice_notes,
    )
    if not result["ok"]:
        return {
            "ok": False,
            "cached": False,
            "paragraph_hash": p_hash,
            "alerts": [],
            "error": result.get("error"),
        }

    alerts = result["alerts"]
    db.set_cached_check(cache_key, "quick", alerts)
    filtered = db.filter_ignored(p_hash, alerts)
    for a in filtered:
        a["paragraph_hash"] = p_hash
        a["source"] = "quick"
    return {
        "ok": True,
        "cached": False,
        "paragraph_hash": p_hash,
        "alerts": filtered,
        "error": None,
    }


@app.post("/api/check/deep")
async def api_check_deep(req: DeepCheckRequest):
    scene_text = (req.scene_text or "").strip()
    if not scene_text:
        raise HTTPException(status_code=400, detail="İncelenecek sahne metni boş.")

    settings = config_store.get_settings()
    model_name = (req.model or settings.get("gemini_model") or DEFAULT_GEMINI_MODEL).strip()
    max_chars = int(settings.get("deep_check_max_context_chars") or 55000)

    # 1) Yalnızca kullanıcının tiklediği referans kaynaklar (chunk + FTS5 RAG)
    enabled_refs = config_store.get_enabled_references()
    enabled_paths: list[str] = []
    for ref in enabled_refs:
        norm = normalize_path(ref["path"])
        doc = db.get_document_by_path(norm)
        needs_index = (not doc) or (db.get_reference_chunk_count(doc["id"]) == 0)
        if needs_index and os.path.isfile(norm):
            try:
                await asyncio.to_thread(index_reference_file, db, norm, True)
            except Exception:
                pass
        enabled_paths.append(norm)

    ref_budget = int(max(12000, max_chars - 1500) * 0.40)
    ref_payload = db.search_reference_chunks(
        scene_text,
        enabled_paths,
        total_char_budget=ref_budget,
        min_per_doc=2,
        max_per_doc=6,
    )

    # 2) Aktif belgeyi ve aktif bölümü belirle (kronoloji güvenliği için)
    active_file = config_store.get_active_file()
    effective_chapter_title = (req.chapter_title or "").strip()
    active_chapter_index: int | None = None
    if active_file:
        active_doc = db.get_document_by_path(active_file)
        if active_doc:
            located = db.find_chapter_for_scene(
                active_doc["id"], scene_text, effective_chapter_title
            )
            if located:
                effective_chapter_title = located.get("title") or effective_chapter_title
                active_chapter_index = located.get("chapter_index")

    # 3) SQLite'taki güncel bölüm özetleri (aktif belge varsa yalnızca ona izole et)
    chapter_summaries = db.get_all_chapter_summaries(active_file, only_active_doc=bool(active_file))

    # 4) FTS5 ile sahnedeki karakter/mekân/terimlerle eşleşen en alakalı eski paragraflar (aktif belge + kronoloji sınırı)
    related_paragraphs = db.search_relevant_paragraphs(
        scene_text,
        limit=8,
        doc_path=active_file,
        max_chapter_index=active_chapter_index,
    )

    result = await gemini_llm.run_deep_check(
        scene_text=scene_text,
        chapter_title=effective_chapter_title,
        references=ref_payload,
        chapter_summaries=chapter_summaries,
        related_paragraphs=related_paragraphs,
        model_name=model_name,
        db=db,
        max_chars=max_chars,
        active_chapter_index=active_chapter_index,
    )

    scene_hash = sha256_text(scene_text)
    filtered = db.filter_ignored(scene_hash, result.get("alerts") or [])
    for a in filtered:
        a["paragraph_hash"] = scene_hash
        a["source"] = "deep"
    result["alerts"] = filtered
    result["paragraph_hash"] = scene_hash

    await ws_manager.broadcast(
        {
            "type": "status",
            "index_state": app_state["index_state"],
            "today_usage": result.get("usage", db.get_today_token_usage()),
        }
    )
    return result


@app.post("/api/alerts/ignore")
async def api_ignore_alert(req: IgnoreAlertRequest):
    db.add_ignored_alert(
        paragraph_hash=req.paragraph_hash,
        signature=req.signature,
        quote=req.quote,
        category=req.category,
    )
    return {"ok": True}


@app.delete("/api/alerts/ignored")
async def api_clear_ignored_alerts():
    count = db.clear_ignored_alerts()
    return {"ok": True, "cleared": count}


@app.get("/api/models/gemini")
async def api_list_gemini_models():
    preferred = config_store.get_settings().get("gemini_model", DEFAULT_GEMINI_MODEL)
    info = await gemini_llm.list_models(preferred_model=preferred)
    app_state["gemini_models"] = info.get("models", [])
    return info


@app.patch("/api/settings")
async def api_update_settings(req: SettingsPatchRequest):
    patch = req.model_dump(exclude_none=True)
    updated = config_store.update_settings(patch)
    if "llama_url" in patch:
        local_llm.set_base_url(updated["llama_url"])
    return {"settings": updated}


# --- WebSocket ---
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws_manager.connect(ws)
    try:
        llama = await local_llm.check_health()
        await ws.send_text(
            json.dumps(
                {
                    "type": "status",
                    "index_state": app_state["index_state"],
                    "llama": llama,
                    "today_usage": db.get_today_token_usage(),
                },
                ensure_ascii=False,
            )
        )
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        ws_manager.disconnect(ws)
    except Exception:
        ws_manager.disconnect(ws)


# --- Statik Word Add-in UI ---
@app.get("/")
async def serve_root():
    return FileResponse(WORD_ADDIN_DIR / "taskpane.html")


@app.get("/taskpane.html")
async def serve_taskpane():
    return FileResponse(WORD_ADDIN_DIR / "taskpane.html")


@app.get("/taskpane.css")
async def serve_css():
    return FileResponse(WORD_ADDIN_DIR / "taskpane.css", media_type="text/css; charset=utf-8")


@app.get("/taskpane.js")
async def serve_js():
    return FileResponse(WORD_ADDIN_DIR / "taskpane.js", media_type="application/javascript; charset=utf-8")


@app.get("/favicon.ico")
async def serve_favicon():
    return FileResponse(WORD_ADDIN_DIR / "assets" / "icon-32.png", media_type="image/png")


if (WORD_ADDIN_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(WORD_ADDIN_DIR / "assets")), name="assets")


def _resolve_ssl_files() -> tuple[str | None, str | None]:
    if SERVER_SSL_CERT_FILE and SERVER_SSL_KEY_FILE and os.path.isfile(SERVER_SSL_CERT_FILE) and os.path.isfile(SERVER_SSL_KEY_FILE):
        return SERVER_SSL_CERT_FILE, SERVER_SSL_KEY_FILE
    default_dir = Path.home() / ".office-addin-dev-certs"
    crt = default_dir / "localhost.crt"
    key = default_dir / "localhost.key"
    if crt.is_file() and key.is_file():
        return str(crt), str(key)
    return None, None


if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1").strip()
    port = int(os.getenv("PORT", "3000").strip())
    cert_file, key_file = _resolve_ssl_files()
    if cert_file and key_file:
        print(f"[WEC] HTTPS sunucusu başlatılıyor: https://localhost:{port}")
        uvicorn.run(
            app,
            host=host,
            port=port,
            ssl_certfile=cert_file,
            ssl_keyfile=key_file,
            log_level="info",
        )
    else:
        print(
            "[WEC] UYARI: SSL sertifikası bulunamadı; HTTP ile başlatılıyor "
            f"(http://localhost:{port}). Sertifika için: npx office-addin-dev-certs install"
        )
        uvicorn.run(app, host=host, port=port, log_level="info")
