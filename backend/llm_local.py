from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

import httpx

from backend.prompts import (
    CHAPTER_MEMORY_RESPONSE_SCHEMA,
    QUICK_CHECK_RESPONSE_SCHEMA,
    build_chapter_memory_messages,
    build_quick_check_messages,
    format_voice_profiles,
)


VALID_CATEGORIES = {
    "yazım": "Yazım",
    "yazim": "Yazım",
    "imla": "Yazım",
    "dilbilgisi": "Yazım",
    "karakter sesi": "Karakter Sesi",
    "karakter": "Karakter Sesi",
    "ses": "Karakter Sesi",
    "diyalog": "Karakter Sesi",
    "ton": "Karakter Sesi",
    "çelişki": "Çelişki",
    "celiski": "Çelişki",
    "süreklilik": "Çelişki",
    "akış": "Akış",
    "akis": "Akış",
    "üslup": "Akış",
    "tekrar": "Akış",
}

VALID_SEVERITIES = {"high", "medium", "low"}


def _normalize_category(value: Any) -> str:
    s = str(value or "").strip().casefold()
    if s in VALID_CATEGORIES:
        return VALID_CATEGORIES[s]
    for k, target in VALID_CATEGORIES.items():
        if k in s:
            return target
    return "Akış"


def _normalize_severity(value: Any) -> str:
    s = str(value or "").strip().casefold()
    if s in VALID_SEVERITIES:
        return s
    if s in ("yüksek", "kritik", "critical", "error"):
        return "high"
    if s in ("düşük", "bilgi", "info"):
        return "low"
    return "medium"


def _strip_code_fences(raw: str) -> str:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return text


def alert_signature(category: str, quote: str, reason: str) -> str:
    base = f"{category}|{quote.strip().casefold()}|{reason.strip().casefold()[:80]}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]


def _normalize_alert_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    category = _normalize_category(item.get("category"))
    severity = _normalize_severity(item.get("severity"))
    quote = str(item.get("quote") or "").strip()
    reason = str(item.get("reason") or "").strip()
    suggestion = str(item.get("suggestion") or "").strip()
    if not reason and not quote:
        return None
    sig = alert_signature(category, quote, reason)
    return {
        "category": category,
        "severity": severity,
        "quote": quote,
        "reason": reason,
        "suggestion": suggestion,
        "signature": sig,
    }


def _norm_cmp(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = s.replace("’", "'").replace("‘", "'").replace("`", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip('"\'')
    return s.strip()


def _tr_lower(text: str) -> str:
    return text.replace("İ", "i").replace("I", "ı").lower()


_PROPER_OR_NUMBER_RE = re.compile(r"(?:^[A-ZÇĞİÖŞÜ]|\d)")


def _is_all_lowercase_turkish(text: str) -> bool:
    tokens = re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü']+", text)
    if not tokens:
        return True
    for tok in tokens:
        clean = tok.strip("'")
        if not clean:
            continue
        if _PROPER_OR_NUMBER_RE.search(clean) or any(ch.isupper() for ch in clean):
            return False
    return True


def _introduces_lowercase_apostrophe(quote: str, suggestion: str) -> bool:
    def _low_apos_words(text: str) -> set[str]:
        out: set[str] = set()
        for tok in re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü']+", text):
            clean = tok.strip("'")
            if "'" in clean and _is_all_lowercase_turkish(clean):
                out.add(clean)
        return out

    return bool(_low_apos_words(suggestion) - _low_apos_words(quote))


def _quote_matches_target(norm_quote_low: str, norm_target_low: str) -> bool:
    if not norm_quote_low or not norm_target_low:
        return False
    if norm_quote_low in norm_target_low:
        return True
    # Model uzun/bölünmüş diyalog alıntısında '...' veya '…' kullandıysa her parçanın sırayla geçtiğini doğrula
    if "..." in norm_quote_low or "…" in norm_quote_low:
        parts = [p.strip() for p in re.split(r"\.{3,}|…", norm_quote_low) if p.strip()]
        if len(parts) >= 2 and all(len(p) >= 3 for p in parts):
            pos = 0
            for part in parts:
                idx = norm_target_low.find(part, pos)
                if idx < 0:
                    return False
                pos = idx + len(part)
            return True
    return False


def validate_quick_check_alerts(
    alerts: list[dict[str, Any]], target_text: str, max_alerts: int = 3
) -> list[dict[str, Any]]:
    """Yerel Hızlı Kontrol uyarılarına cerrahi, deterministik kalite filtreleri uygular."""
    if not alerts or not (target_text or "").strip():
        return []

    norm_target = _tr_lower(_norm_cmp(target_text))
    filtered: list[dict[str, Any]] = []
    seen_quotes: set[str] = set()

    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        category = str(alert.get("category") or "").strip()
        severity = str(alert.get("severity") or "medium").strip().casefold()
        quote = str(alert.get("quote") or "").strip()
        reason = str(alert.get("reason") or "").strip()
        suggestion = str(alert.get("suggestion") or "").strip()

        # 1) Düşük öncelikli / kozmetik uyarıları ele
        if severity == "low":
            continue

        # 2) Boş veya hedef metinde birebir geçmeyen alıntıları ele
        norm_quote = _norm_cmp(quote)
        if not norm_quote:
            continue
        norm_quote_low = _tr_lower(norm_quote)
        if not _quote_matches_target(norm_quote_low, norm_target):
            continue

        # 3) Önerisi alıntıyla birebir aynı (no-op) veya Yazım için boş önerili uyarıları ele
        norm_sugg = _norm_cmp(suggestion)
        if norm_sugg and _tr_lower(norm_sugg) == norm_quote_low:
            continue
        if category == "Yazım" and not norm_sugg:
            continue

        reason_low = _tr_lower(reason)

        # 4) Özel ad olmayan küçük harfli kelimelerde uydurma kesme işareti kurallarını ele
        if category == "Yazım":
            if "kesme" in reason_low and _is_all_lowercase_turkish(norm_quote):
                # Gerçekten yanlışlıkla konmuş bir kesme işaretini kaldırmıyorsa ele
                if "'" not in norm_quote or "'" in norm_sugg:
                    continue
            if _introduces_lowercase_apostrophe(norm_quote, norm_sugg):
                continue

        if norm_quote_low in seen_quotes:
            continue
        seen_quotes.add(norm_quote_low)
        filtered.append(alert)

    # Yüksek öncelikli uyarıları öncele ve en fazla max_alerts adet döndür
    filtered.sort(key=lambda a: 0 if a.get("severity") == "high" else 1)
    return filtered[:max_alerts]


def validate_deep_check_alerts(
    alerts: list[dict[str, Any]],
    scene_text: str,
    allow_low: bool = False,
    max_alerts: int = 8,
) -> list[dict[str, Any]]:
    """Derin Kontrol uyarılarına şema, alıntı sadakati ve kozmetik/no-op filtreleri uygular."""
    if not alerts or not (scene_text or "").strip():
        return []

    norm_scene = _tr_lower(_norm_cmp(scene_text))
    filtered: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        category = str(alert.get("category") or "").strip()
        severity = str(alert.get("severity") or "medium").strip().casefold()
        quote = str(alert.get("quote") or "").strip()
        reason = str(alert.get("reason") or "").strip()
        suggestion = str(alert.get("suggestion") or "").strip()

        # 1) Kozmetik / düşük öncelikli uyarıları ele
        if not allow_low and severity == "low":
            continue

        # 2) Derin kontrolde küçük yazım/imla sızıntısını ele
        if category == "Yazım":
            continue

        # 3) Gerekçesi boş uyarıları ele
        if not reason:
            continue

        # 4) Boş veya sahnede birebir geçmeyen alıntıları ele
        norm_quote = _norm_cmp(quote)
        if not norm_quote:
            continue
        norm_quote_low = _tr_lower(norm_quote)
        if not _quote_matches_target(norm_quote_low, norm_scene):
            continue

        # 5) Önerisi alıntıyla birebir aynı (no-op) uyarıları ele
        norm_sugg = _norm_cmp(suggestion)
        if norm_sugg and _tr_lower(norm_sugg) == norm_quote_low:
            continue

        dedupe_key = (category, norm_quote_low)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        filtered.append(alert)

    filtered.sort(key=lambda a: 0 if a.get("severity") == "high" else 1)
    return filtered[:max_alerts]


def parse_alerts_json(raw: str) -> list[dict[str, Any]]:
    """LLM yanıtını kesin şemaya normalize eder; geçersiz JSON'da asla çökmez."""
    cleaned = _strip_code_fences(raw)
    if not cleaned:
        return []

    parsed: Any = None
    candidates = [cleaned]

    # Metin içinde {...} veya [...] çıkar (önce doğrudan JSON, sonra bracket/brace)
    brace_match = re.search(r"\{[\s\S]*\}", cleaned)
    bracket_match = re.search(r"\[[\s\S]*\]", cleaned)
    if cleaned.startswith("{") and brace_match:
        candidates.append(brace_match.group(0))
        if bracket_match:
            candidates.append(bracket_match.group(0))
    else:
        if bracket_match:
            candidates.append(bracket_match.group(0))
        if brace_match:
            candidates.append(brace_match.group(0))

    for cand in candidates:
        try:
            parsed = json.loads(cand)
            break
        except Exception:
            continue

    if parsed is None:
        return []

    items: list[Any]
    if isinstance(parsed, list):
        items = parsed
    elif isinstance(parsed, dict):
        if parsed.get("has_error") is False and not parsed.get("alerts"):
            return []
        if isinstance(parsed.get("alerts"), list):
            items = parsed["alerts"]
        elif isinstance(parsed.get("warnings"), list):
            items = parsed["warnings"]
        elif isinstance(parsed.get("issues"), list):
            items = parsed["issues"]
        elif parsed.get("has_error") is False:
            return []
        else:
            items = [parsed]
    else:
        return []

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in items:
        norm = _normalize_alert_item(it)
        if norm and norm["signature"] not in seen:
            seen.add(norm["signature"])
            out.append(norm)
    return out


def parse_json_object(raw: str) -> dict[str, Any]:
    cleaned = _strip_code_fences(raw)
    if not cleaned:
        return {}
    candidates = [cleaned]
    brace_match = re.search(r"\{[\s\S]*\}", cleaned)
    if brace_match:
        candidates.append(brace_match.group(0))
    for cand in candidates:
        try:
            data = json.loads(cand)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


class LocalLLMClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8080", model_name: str = "gemma-4-12b"):
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name

    def set_base_url(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    async def check_health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=2.5, headers={"Connection": "close"}) as client:
                r = await client.get(f"{self.base_url}/health")
                if r.status_code == 200:
                    return {"online": True, "url": self.base_url, "detail": "ok"}
                # Bazı sürümlerde /v1/models yanıt verir
                r2 = await client.get(f"{self.base_url}/v1/models")
                if r2.status_code == 200:
                    return {"online": True, "url": self.base_url, "detail": "models_ok"}
                return {"online": False, "url": self.base_url, "detail": f"HTTP {r.status_code}"}
        except Exception as exc:
            return {"online": False, "url": self.base_url, "detail": type(exc).__name__}

    async def _chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int = 1024,
        timeout: float = 45.0,
        response_format: dict[str, Any] | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        min_p: float | None = None,
        repeat_penalty: float | None = None,
    ) -> tuple[str | None, str | None]:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if top_p is not None:
            payload["top_p"] = top_p
        if top_k is not None:
            payload["top_k"] = top_k
        if min_p is not None:
            payload["min_p"] = min_p
        if repeat_penalty is not None:
            payload["repeat_penalty"] = repeat_penalty
        if response_format is not None:
            payload["response_format"] = response_format
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/v1/chat/completions",
                    json=payload,
                )
                # Bazı llama-server sürümleri strict json_schema'yı reddederse şemasız bir kez daha dene
                if resp.status_code in (400, 422) and "response_format" in payload:
                    fallback_payload = dict(payload)
                    fallback_payload.pop("response_format", None)
                    resp = await client.post(
                        f"{self.base_url}/v1/chat/completions",
                        json=fallback_payload,
                    )
                if resp.status_code != 200:
                    return None, f"llama-server HTTP {resp.status_code}"
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    return None, "Boş LLM yanıtı"
                content = choices[0].get("message", {}).get("content", "")
                return str(content or ""), None
        except httpx.ConnectError:
            return None, "Yerel llama-server kapalı (127.0.0.1:8080)."
        except httpx.TimeoutException:
            return None, "Yerel llama-server zaman aşımına uğradı."
        except Exception as exc:
            return None, f"llama-server hatası: {exc}"

    async def run_quick_check(
        self,
        target_text: str,
        context_before: list[str] | None = None,
        context_after: list[str] | None = None,
        chapter_title: str = "",
        voice_notes: str = "",
    ) -> dict[str, Any]:
        if not target_text or not target_text.strip():
            return {"ok": True, "alerts": [], "error": None}
        messages = build_quick_check_messages(
            target_text=target_text,
            context_before=context_before,
            context_after=context_after,
            chapter_title=chapter_title,
            voice_notes=voice_notes,
        )
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "quick_check_result",
                "strict": True,
                "schema": QUICK_CHECK_RESPONSE_SCHEMA,
            },
        }
        raw, err = await self._chat(
            messages,
            temperature=0.0,
            top_p=0.85,
            top_k=20,
            min_p=0.05,
            max_tokens=768,
            timeout=45.0,
            response_format=response_format,
        )
        if err:
            return {"ok": False, "alerts": [], "error": err}
        parsed = parse_alerts_json(raw or "")
        alerts = validate_quick_check_alerts(parsed, target_text)
        return {"ok": True, "alerts": alerts, "error": None}

    async def update_chapter_memory(
        self,
        chapter_title: str,
        chapter_text: str,
        prior_voice_notes: str = "",
    ) -> dict[str, str] | None:
        if not chapter_text or not chapter_text.strip():
            return {"summary": "", "voice_notes": ""}
        messages = build_chapter_memory_messages(
            chapter_title, chapter_text, prior_voice_notes=prior_voice_notes
        )
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "chapter_memory_result",
                "strict": True,
                "schema": CHAPTER_MEMORY_RESPONSE_SCHEMA,
            },
        }
        raw, err = await self._chat(
            messages,
            temperature=0.1,
            max_tokens=1024,
            timeout=75.0,
            response_format=response_format,
        )
        if err or not raw:
            return None
        data = parse_json_object(raw)
        if not data:
            return None
        summary = str(data.get("summary") or "").strip()
        profiles = data.get("voice_profiles")
        if isinstance(profiles, list):
            voice_notes = format_voice_profiles(profiles).strip()
        else:
            voice_notes = str(data.get("voice_notes") or "").strip()
        if not summary and not voice_notes:
            return None
        return {"summary": summary, "voice_notes": voice_notes}
