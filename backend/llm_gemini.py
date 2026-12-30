from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from backend.db import Database
from backend.llm_local import parse_alerts_json, validate_deep_check_alerts
from backend.prompts import build_deep_check_prompt


FALLBACK_MODELS = [
    "gemini-2.5-pro",
    "gemini-4-neon",
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
]

EXCLUDE_MODEL_TOKENS = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "image",
    "nano-banana",
    "audio",
    "robotics",
    "computer-use",
    "lyria",
    "aqa",
)


def _ensure_safe_ssl_env() -> None:
    """Yerel uvicorn localhost.crt sertifikası SSL_CERT_FILE olarak kalmışsa outbound HTTPS için certifi kullan."""
    ssl_cert = os.environ.get("SSL_CERT_FILE", "").strip()
    if not ssl_cert:
        return
    low = ssl_cert.casefold()
    if low.endswith("localhost.crt") or ".office-addin-dev-certs" in low:
        try:
            import certifi

            os.environ["SSL_CERT_FILE"] = certifi.where()
        except Exception:
            os.environ.pop("SSL_CERT_FILE", None)


def _extract_model_version(name: str) -> float:
    low = name.casefold()
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", low)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    m2 = re.search(r"omni-(\d+(?:\.\d+)?)", low)
    if m2:
        try:
            return float(m2.group(1))
        except ValueError:
            pass
    if "omni" in low and "flash" in low:
        return 1.0
    return 0.0


def _classify_gemini_model(name: str, display_name: str = "") -> dict[str, Any]:
    low = name.casefold()
    version = _extract_model_version(low)
    is_preview = ("preview" in low) or ("exp" in low)

    # Aynı sürüm içinde katman sırası: ultra > pro > neon > flash > flash-lite > diğerleri
    if "ultra" in low:
        tier = 60
    elif "pro" in low:
        tier = 50
    elif "neon" in low:
        tier = 40
    elif "flash-lite" in low or "lite" in low:
        tier = 20
    elif "omni" in low and "flash" in low:
        tier = 25
    elif "flash" in low:
        tier = 30
    else:
        tier = 10

    return {
        "id": name,
        "display_name": display_name or name,
        "badge": "",
        "tier": tier,
        "version": version,
        "is_preview": is_preview,
        "label": name,
    }


def _sort_model_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Önce ana sürüm büyükten küçüğe (4.x > 3.x > 2.5 > 2.0 > 1.5), aynı sürüm içinde katman sırası
    return sorted(
        items,
        key=lambda x: (-x["version"], -x["tier"], 1 if x["is_preview"] else 0, x["id"]),
    )


def _apply_model_badges(sorted_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not sorted_items:
        return sorted_items
    names = [it["id"] for it in sorted_items]
    recommended = _pick_recommended_default(names)
    strongest_id = sorted_items[0]["id"]
    top_version = sorted_items[0]["version"]

    for it in sorted_items:
        mid = it["id"]
        if mid == strongest_id and mid == recommended:
            badge = "[En Güçlü · F/P Önerilen]"
        elif mid == strongest_id or (it["version"] == top_version and it["tier"] >= 50):
            badge = "[En Güçlü]"
        elif mid == recommended:
            badge = "[F/P Önerilen]"
        elif "lite" in mid.casefold() or (it["version"] <= 2.5 and it["tier"] <= 30):
            badge = "[Ekonomik]"
        else:
            badge = ""
        it["badge"] = badge
        it["label"] = f"{mid} {badge}".strip()
    return sorted_items


def _build_model_items(names: list[str]) -> list[dict[str, Any]]:
    return _apply_model_badges(_sort_model_items([_classify_gemini_model(n) for n in names]))


def _pick_recommended_default(models: list[str]) -> str:
    if "gemini-4-neon" in models:
        return "gemini-4-neon"
    neon_matches = [m for m in models if "neon" in m.casefold()]
    if neon_matches:
        return neon_matches[0]
    flash_matches = [
        m
        for m in models
        if "flash" in m.casefold() and "lite" not in m.casefold() and "omni" not in m.casefold()
    ]
    if flash_matches:
        return flash_matches[0]
    if models:
        return models[0]
    return "gemini-4-neon"


def _pick_default_model(models: list[str], preferred: str) -> str:
    recommended = _pick_recommended_default(models)
    pref = (preferred or "").strip()
    if pref and pref in models:
        return pref
    return recommended


class GeminiClient:
    def __init__(self, api_key: str = "", default_model: str = "gemini-4-neon"):
        self._api_key = (api_key or "").strip()
        self.default_model = (default_model or "gemini-4-neon").strip()
        self._cached_items: list[dict[str, Any]] = []

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    def _make_client(self):
        _ensure_safe_ssl_env()
        from google import genai

        return genai.Client(api_key=self._api_key)

    def _list_models_sync(self, preferred_model: str) -> dict[str, Any]:
        if not self.is_configured:
            items = _build_model_items(FALLBACK_MODELS)
            names = [it["id"] for it in items]
            recommended = _pick_recommended_default(names)
            return {
                "api_key_configured": False,
                "models": names,
                "model_items": items,
                "recommended_default": recommended,
                "selected_model": _pick_default_model(names, preferred_model or self.default_model),
                "source": "fallback_no_key",
                "error": "GEMINI_API_KEY .env içinde tanımlı değil.",
            }
        try:
            client = self._make_client()
            found_map: dict[str, dict[str, Any]] = {}
            for m in client.models.list():
                name = str(getattr(m, "name", "") or "")
                if name.startswith("models/"):
                    name = name[len("models/") :]
                low = name.casefold()
                if not name or "gemini" not in low:
                    continue
                if any(tok in low for tok in EXCLUDE_MODEL_TOKENS):
                    continue
                actions = (
                    getattr(m, "supported_actions", None)
                    or getattr(m, "supported_generation_methods", None)
                    or []
                )
                if actions:
                    act_str = " ".join(str(a).casefold() for a in actions)
                    if "generatecontent" not in act_str and "generate_content" not in act_str:
                        continue
                if name not in found_map:
                    display_name = str(getattr(m, "display_name", "") or name)
                    found_map[name] = _classify_gemini_model(name, display_name)

            items = _apply_model_badges(_sort_model_items(list(found_map.values())))
            if not items:
                items = _build_model_items(FALLBACK_MODELS)
            self._cached_items = items
            names = [it["id"] for it in items]
            recommended = _pick_recommended_default(names)
            selected = _pick_default_model(names, preferred_model or self.default_model)
            return {
                "api_key_configured": True,
                "models": names,
                "model_items": items,
                "recommended_default": recommended,
                "selected_model": selected,
                "source": "google_ai_studio",
                "error": None,
            }
        except Exception as exc:
            items = self._cached_items or _build_model_items(FALLBACK_MODELS)
            names = [it["id"] for it in items]
            recommended = _pick_recommended_default(names)
            return {
                "api_key_configured": True,
                "models": names,
                "model_items": items,
                "recommended_default": recommended,
                "selected_model": _pick_default_model(names, preferred_model or self.default_model),
                "source": "fallback_error",
                "error": f"Google AI Studio model listesi alınamadı: {type(exc).__name__}: {exc}",
            }

    async def list_models(self, preferred_model: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(self._list_models_sync, preferred_model or self.default_model)

    def _run_deep_check_sync(
        self,
        scene_text: str,
        chapter_title: str,
        references: list[dict[str, Any]],
        chapter_summaries: list[dict[str, Any]],
        related_paragraphs: list[dict[str, Any]],
        model_name: str,
        db: Database,
        max_chars: int,
        active_chapter_index: int | None = None,
    ) -> dict[str, Any]:
        if not self.is_configured:
            return {
                "ok": False,
                "alerts": [],
                "model": model_name,
                "usage": db.get_today_token_usage(),
                "call_tokens": {"input_tokens": 0, "output_tokens": 0},
                "error": "GEMINI_API_KEY tanımlı değil. Lütfen .env dosyasına Google AI Studio API anahtarınızı ekleyin.",
            }

        from google.genai import types

        system_prompt, user_prompt = build_deep_check_prompt(
            scene_text=scene_text,
            chapter_title=chapter_title,
            references=references,
            chapter_summaries=chapter_summaries,
            related_paragraphs=related_paragraphs,
            max_chars=max_chars,
            active_chapter_index=active_chapter_index,
        )
        prompt_chars = len(system_prompt) + len(user_prompt)
        distinct_refs = {r.get("doc_path") or r.get("doc_title") or r.get("title") for r in references}
        non_empty_summaries = sum(
            1
            for ch in chapter_summaries
            if (ch.get("live_summary") or "").strip() or (ch.get("voice_notes") or "").strip()
        )
        chosen_model = (model_name or self.default_model).strip()
        try:
            client = self._make_client()
            response = client.models.generate_content(
                model=chosen_model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.15,
                    response_mime_type="application/json",
                ),
            )
            raw_text = getattr(response, "text", None) or ""
            usage_meta = getattr(response, "usage_metadata", None)
            in_tok = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
            out_tok = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
            today_usage = db.record_token_usage(in_tok, out_tok)
            raw_alerts = parse_alerts_json(raw_text)
            alerts = validate_deep_check_alerts(raw_alerts, scene_text)
            return {
                "ok": True,
                "alerts": alerts,
                "model": chosen_model,
                "usage": today_usage,
                "call_tokens": {"input_tokens": in_tok, "output_tokens": out_tok},
                "context_stats": {
                    "reference_count": len(distinct_refs),
                    "reference_chunk_count": len(references),
                    "chapter_summary_count": non_empty_summaries,
                    "related_paragraph_count": len(related_paragraphs),
                    "prompt_chars": prompt_chars,
                    "max_chars": max_chars,
                    "estimated_tokens": round(prompt_chars / 3.6),
                    "filtered_out_count": max(0, len(raw_alerts) - len(alerts)),
                },
                "error": None,
            }
        except Exception as exc:
            return {
                "ok": False,
                "alerts": [],
                "model": chosen_model,
                "usage": db.get_today_token_usage(),
                "call_tokens": {"input_tokens": 0, "output_tokens": 0},
                "error": f"Google AI Studio hatası: {type(exc).__name__}: {exc}",
            }

    async def run_deep_check(
        self,
        scene_text: str,
        chapter_title: str,
        references: list[dict[str, Any]],
        chapter_summaries: list[dict[str, Any]],
        related_paragraphs: list[dict[str, Any]],
        model_name: str,
        db: Database,
        max_chars: int = 55000,
        active_chapter_index: int | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._run_deep_check_sync,
            scene_text,
            chapter_title,
            references,
            chapter_summaries,
            related_paragraphs,
            model_name,
            db,
            max_chars,
            active_chapter_index,
        )
