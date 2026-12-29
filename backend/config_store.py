from __future__ import annotations

import json
import os
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def normalize_path(path: str) -> str:
    return os.path.abspath(os.path.normpath(path.strip().strip('"')))


def path_key(path: str) -> str:
    return os.path.normcase(normalize_path(path))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DEFAULT_CONFIG: dict[str, Any] = {
    "working_files": [],
    "active_file": None,
    "reference_sources": [],
    "settings": {
        "auto_ctrl_s": True,
        "auto_idle_8s": True,
        "idle_seconds": 8,
        "gemini_model": "gemini-4-neon",
        "llama_url": "http://127.0.0.1:8080",
        "deep_check_max_context_chars": 55000,
    },
}


class ConfigStore:
    def __init__(self, config_path: Path, default_llama_url: str | None = None, default_gemini_model: str | None = None):
        self.config_path = Path(config_path)
        self._lock = threading.RLock()
        self._data = deepcopy(DEFAULT_CONFIG)
        if default_llama_url:
            self._data["settings"]["llama_url"] = default_llama_url
        if default_gemini_model:
            self._data["settings"]["gemini_model"] = default_gemini_model
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.config_path.exists():
                self._save_locked()
                return
            try:
                raw = self.config_path.read_text(encoding="utf-8")
                loaded = json.loads(raw)
                if not isinstance(loaded, dict):
                    self._save_locked()
                    return
                merged = deepcopy(DEFAULT_CONFIG)
                if isinstance(loaded.get("working_files"), list):
                    merged["working_files"] = loaded["working_files"]
                active = loaded.get("active_file")
                merged["active_file"] = active if isinstance(active, str) and active.strip() else None
                if isinstance(loaded.get("reference_sources"), list):
                    merged["reference_sources"] = loaded["reference_sources"]
                if isinstance(loaded.get("settings"), dict):
                    merged["settings"].update(loaded["settings"])
                self._data = merged
            except Exception:
                # Bozuk config.json durumunda varsayılanla devam et
                self._save_locked()

    def _save_locked(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.config_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, self.config_path)

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self._data)

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self._data["settings"])

    def get_active_file(self) -> str | None:
        with self._lock:
            return self._data.get("active_file")

    def get_working_files(self) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._data["working_files"])

    def get_reference_sources(self) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._data["reference_sources"])

    def get_enabled_references(self) -> list[dict[str, Any]]:
        with self._lock:
            return [deepcopy(item) for item in self._data["reference_sources"] if item.get("enabled", True)]

    def add_working_file(self, path: str, set_active: bool = True) -> dict[str, Any]:
        norm = normalize_path(path)
        key = path_key(norm)
        name = os.path.basename(norm)
        with self._lock:
            existing = next((f for f in self._data["working_files"] if path_key(f["path"]) == key), None)
            if existing is None:
                entry = {"path": norm, "name": name, "added_at": _now_iso()}
                self._data["working_files"].append(entry)
            else:
                existing["path"] = norm
                existing["name"] = name
                entry = existing
            if set_active or not self._data.get("active_file"):
                self._data["active_file"] = norm
            self._save_locked()
            return deepcopy(entry)

    def remove_working_file(self, path: str) -> bool:
        key = path_key(path)
        with self._lock:
            before = len(self._data["working_files"])
            self._data["working_files"] = [
                f for f in self._data["working_files"] if path_key(f["path"]) != key
            ]
            removed = len(self._data["working_files"]) < before
            active = self._data.get("active_file")
            if active and path_key(active) == key:
                self._data["active_file"] = (
                    self._data["working_files"][0]["path"] if self._data["working_files"] else None
                )
            if removed:
                self._save_locked()
            return removed

    def set_active_file(self, path: str) -> str | None:
        norm = normalize_path(path)
        key = path_key(norm)
        with self._lock:
            match = next((f for f in self._data["working_files"] if path_key(f["path"]) == key), None)
            if match is None:
                return None
            self._data["active_file"] = match["path"]
            self._save_locked()
            return match["path"]

    def add_reference_source(self, path: str, enabled: bool = True) -> dict[str, Any]:
        norm = normalize_path(path)
        key = path_key(norm)
        name = os.path.basename(norm)
        ext = Path(norm).suffix.lower()
        with self._lock:
            existing = next((r for r in self._data["reference_sources"] if path_key(r["path"]) == key), None)
            if existing is None:
                entry = {
                    "path": norm,
                    "name": name,
                    "ext": ext,
                    "enabled": bool(enabled),
                    "added_at": _now_iso(),
                }
                self._data["reference_sources"].append(entry)
            else:
                existing["path"] = norm
                existing["name"] = name
                existing["ext"] = ext
                existing["enabled"] = bool(enabled)
                entry = existing
            self._save_locked()
            return deepcopy(entry)

    def remove_reference_source(self, path: str) -> bool:
        key = path_key(path)
        with self._lock:
            before = len(self._data["reference_sources"])
            self._data["reference_sources"] = [
                r for r in self._data["reference_sources"] if path_key(r["path"]) != key
            ]
            removed = len(self._data["reference_sources"]) < before
            if removed:
                self._save_locked()
            return removed

    def toggle_reference_source(self, path: str, enabled: bool) -> dict[str, Any] | None:
        key = path_key(path)
        with self._lock:
            match = next((r for r in self._data["reference_sources"] if path_key(r["path"]) == key), None)
            if match is None:
                return None
            match["enabled"] = bool(enabled)
            self._save_locked()
            return deepcopy(match)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "auto_ctrl_s",
            "auto_idle_8s",
            "idle_seconds",
            "gemini_model",
            "llama_url",
            "deep_check_max_context_chars",
        }
        with self._lock:
            for k, v in patch.items():
                if k in allowed and v is not None:
                    if k in ("auto_ctrl_s", "auto_idle_8s"):
                        self._data["settings"][k] = bool(v)
                    elif k == "idle_seconds":
                        self._data["settings"][k] = max(2, min(120, int(v)))
                    elif k == "deep_check_max_context_chars":
                        self._data["settings"][k] = max(10000, min(500000, int(v)))
                    else:
                        self._data["settings"][k] = str(v).strip()
            self._save_locked()
            return deepcopy(self._data["settings"])
