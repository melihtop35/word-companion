from __future__ import annotations

import os
import threading
from typing import Callable

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from backend.config_store import normalize_path, path_key


def _is_temp_word_file(path: str) -> bool:
    name = os.path.basename(path)
    low = name.casefold()
    if name.startswith("~$") or low.startswith("~wrl"):
        return True
    if low.endswith(".tmp") or low.endswith(".part"):
        return True
    return False


class _DocxEventHandler(FileSystemEventHandler):
    def __init__(self, watcher: "DocxWatcher"):
        super().__init__()
        self._watcher = watcher

    def _handle_path(self, path: str | None) -> None:
        if not path or _is_temp_word_file(path):
            return
        if not path.casefold().endswith(".docx"):
            return
        self._watcher._schedule_event(path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._handle_path(str(event.src_path))

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._handle_path(str(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            # Windows Word Ctrl+S genellikle geçici dosyayı gerçek .docx üzerine taşır (atomic rename)
            dest = getattr(event, "dest_path", None)
            self._handle_path(str(dest) if dest else None)


class DocxWatcher:
    def __init__(self, on_file_saved: Callable[[str], None], debounce_ms: int = 800):
        self.on_file_saved = on_file_saved
        self.debounce_sec = max(0.2, debounce_ms / 1000.0)
        self._lock = threading.RLock()
        self._watched_files: dict[str, str] = {}  # path_key -> normalized_path
        self._timers: dict[str, threading.Timer] = {}
        self._observer: Observer | None = None
        self._handler = _DocxEventHandler(self)
        self._running = False

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._observer = Observer()
            self._observer.daemon = True
            self._observer.start()
            self._running = True
            self._reschedule_watches_locked()

    def stop(self) -> None:
        with self._lock:
            for t in self._timers.values():
                t.cancel()
            self._timers.clear()
            if self._observer is not None:
                try:
                    self._observer.stop()
                    self._observer.join(timeout=2.0)
                except Exception:
                    pass
                self._observer = None
            self._running = False

    def update_watched_files(self, paths: list[str]) -> None:
        with self._lock:
            mapping: dict[str, str] = {}
            for p in paths:
                if not p:
                    continue
                norm = normalize_path(p)
                mapping[path_key(norm)] = norm
            self._watched_files = mapping
            if self._running:
                self._reschedule_watches_locked()

    def _reschedule_watches_locked(self) -> None:
        if self._observer is None:
            return
        self._observer.unschedule_all()
        dirs: set[str] = set()
        for norm_path in self._watched_files.values():
            parent = os.path.dirname(norm_path)
            if parent and os.path.isdir(parent):
                dirs.add(parent)
        for d in sorted(dirs):
            try:
                self._observer.schedule(self._handler, d, recursive=False)
            except Exception:
                pass

    def _schedule_event(self, raw_path: str) -> None:
        key = path_key(raw_path)
        with self._lock:
            norm = self._watched_files.get(key)
            if not norm:
                return
            old_timer = self._timers.pop(key, None)
            if old_timer:
                old_timer.cancel()
            timer = threading.Timer(self.debounce_sec, self._fire, args=(key, norm))
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def _fire(self, key: str, norm_path: str) -> None:
        with self._lock:
            self._timers.pop(key, None)
        if os.path.isfile(norm_path):
            try:
                self.on_file_saved(norm_path)
            except Exception:
                pass
