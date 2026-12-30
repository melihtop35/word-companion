from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any


QUICK_CHECK_CACHE_VERSION = "v4"
QUICK_CONTEXT_BEFORE_MAX = 5
QUICK_CONTEXT_AFTER_MAX = 3


def _tr_lower(text: str) -> str:
    return (text or "").replace("İ", "i").replace("I", "ı").lower()


def build_quick_cache_key(
    target_text: str,
    context_before: list[str] | None = None,
    context_after: list[str] | None = None,
    chapter_title: str = "",
    voice_notes: str = "",
) -> str:
    """Hızlı kontrol önbellek anahtarını hedef metin + aktif bağlam + ses kartı üzerinden üretir."""
    clean_before = [ln.strip() for ln in (context_before or []) if ln and ln.strip()][-QUICK_CONTEXT_BEFORE_MAX:]
    clean_after = [ln.strip() for ln in (context_after or []) if ln and ln.strip()][:QUICK_CONTEXT_AFTER_MAX]
    payload = {
        "v": QUICK_CHECK_CACHE_VERSION,
        "target": (target_text or "").strip(),
        "before": clean_before,
        "after": clean_after,
        "chapter": (chapter_title or "").strip(),
        "voice": (voice_notes or "").strip(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _doc_label(item: dict[str, Any]) -> str:
    title = (item.get("doc_title") or "").strip()
    if title:
        return title
    path = (item.get("doc_path") or "").strip()
    return os.path.basename(path) if path else ""


def _compact_text(text: str, limit: int = 240) -> str:
    flat = re.sub(r"\s+", " ", (text or "")).strip()
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0].rstrip(".,;:")
    return (cut if len(cut) >= limit // 2 else flat[:limit].rstrip()) + "..."


def _select_chapter_summaries_for_budget(
    scene_text: str,
    chapter_title: str,
    chapter_summaries: list[dict[str, Any]],
    sum_budget: int,
    active_chapter_index: int | None = None,
) -> tuple[str, list[str]]:
    """Bütçeyi aşan bölüm özetlerinde yakınlık + sahne alakası + kronolojik kilometre taşlarıyla hibrit seçim yapar."""
    non_empty = [
        ch
        for ch in chapter_summaries
        if (ch.get("live_summary") or "").strip() or (ch.get("voice_notes") or "").strip()
    ]
    if not non_empty:
        return "(Henüz bölüm özeti üretilmedi)", []

    doc_labels = [_doc_label(ch) for ch in non_empty if _doc_label(ch)]
    distinct_docs = list(dict.fromkeys(doc_labels))
    multi_doc = len(distinct_docs) > 1

    def _format_line(ch: dict[str, Any], compact: bool = False) -> str:
        ch_title = ch.get("title", "Bölüm")
        d_label = _doc_label(ch)
        head = f"[{d_label} · {ch_title}]" if (multi_doc and d_label) else ch_title
        summary = (ch.get("live_summary") or "").strip()
        voice = (ch.get("voice_notes") or "").strip()
        if compact:
            body = _compact_text(summary or voice, limit=220)
            return f"- **{head}**: {body}"
        line = f"- **{head}**: {summary}"
        if voice:
            line += f" | Ses: {voice}"
        return line

    # Tümü bütçeye sığıyorsa eksiksiz kronolojik sırayla döndür
    full_lines = [_format_line(ch, compact=False) for ch in non_empty]
    if sum(len(ln) + 1 for ln in full_lines) <= sum_budget:
        return "\n".join(full_lines), distinct_docs

    n = len(non_empty)
    ch_title_norm = _tr_lower((chapter_title or "").strip())
    active_pos: int | None = None
    if active_chapter_index is not None:
        for i, ch in enumerate(non_empty):
            if ch.get("chapter_index") == active_chapter_index:
                active_pos = i
                break
        if active_pos is None:
            for i in range(n - 1, -1, -1):
                c_idx = non_empty[i].get("chapter_index")
                if c_idx is not None and int(c_idx) < int(active_chapter_index):
                    active_pos = i
                    break
    if active_pos is None and ch_title_norm:
        for i, ch in enumerate(non_empty):
            t_norm = _tr_lower((ch.get("title") or "").strip())
            if t_norm == ch_title_norm:
                active_pos = i
                break
        if active_pos is None:
            for i, ch in enumerate(non_empty):
                t_norm = _tr_lower((ch.get("title") or "").strip())
                if t_norm and (ch_title_norm in t_norm or t_norm in ch_title_norm):
                    active_pos = i
                    break

    # Sahne metninden genel alaka anahtarları (tam + 4 harfli önek, Türkçe çekim toleransı için)
    scene_tokens = {
        tok for tok in re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]+", _tr_lower(scene_text)) if len(tok) >= 4
    }
    scene_prefixes = {tok[:4] for tok in scene_tokens if len(tok) >= 5}

    relevance: dict[int, float] = {}
    for i, ch in enumerate(non_empty):
        blob = _tr_lower(
            f"{ch.get('title') or ''} {ch.get('live_summary') or ''} {ch.get('voice_notes') or ''}"
        )
        blob_tokens = {tok for tok in re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]+", blob) if len(tok) >= 4}
        exact_hits = len(scene_tokens & blob_tokens)
        pref_hits = len(scene_prefixes & {t[:4] for t in blob_tokens if len(t) >= 5})
        relevance[i] = exact_hits * 2.0 + pref_hits * 0.5

    # Tier 1: Yakınlık penceresi + sahneyle en alakalı 6 bölüm (tam detay)
    tier1_indices: set[int] = set()
    if active_pos is not None:
        for i in range(max(0, active_pos - 4), min(n, active_pos + 2)):
            tier1_indices.add(i)
    else:
        tier1_indices.add(0)
        for i in range(max(0, n - 4), n):
            tier1_indices.add(i)

    top_rel = sorted(
        [i for i in range(n) if i not in tier1_indices and relevance[i] > 0],
        key=lambda i: (-relevance[i], i),
    )[:6]
    tier1_indices.update(top_rel)

    selected_mode: dict[int, bool] = {}  # idx -> compact?
    used_chars = 0
    note_reserve = 110

    def _try_add(idx: int, compact: bool) -> bool:
        nonlocal used_chars
        if idx in selected_mode:
            return False
        ln = _format_line(non_empty[idx], compact=compact)
        cost = len(ln) + 1
        if used_chars + cost > sum_budget - note_reserve:
            return False
        selected_mode[idx] = compact
        used_chars += cost
        return True

    # Önce Tier 1 (tam), bütçe daralırsa kompakt dene
    t1_ordered = sorted(tier1_indices, key=lambda i: (-relevance[i], -i))
    for idx in t1_ordered:
        if not _try_add(idx, compact=False):
            _try_add(idx, compact=True)

    # Tier 2a: Kalan sahneyle alakalı bölümler (kompakt)
    rem_rel = sorted(
        [i for i in range(n) if i not in selected_mode and relevance[i] > 0],
        key=lambda i: (-relevance[i], i),
    )
    for idx in rem_rel:
        _try_add(idx, compact=True)

    # Tier 2b: Tüm zaman çizgisinden eşit aralıklı kilometre taşları (kompakt)
    step = max(1, n // 16)
    milestones = list(range(0, n, step))
    if (n - 1) not in milestones:
        milestones.append(n - 1)
    for idx in milestones:
        _try_add(idx, compact=True)

    # Tier 2c: Kalan boşluğu aktif bölüme (yoksa sona) en yakın bölümlerle doldur
    anchor = active_pos if active_pos is not None else (n - 1)
    nearest_rest = sorted(
        [i for i in range(n) if i not in selected_mode],
        key=lambda i: (abs(i - anchor), -i),
    )
    for idx in nearest_rest:
        if not _try_add(idx, compact=True):
            if sum_budget - note_reserve - used_chars < 80:
                break

    lines = [_format_line(non_empty[i], compact=selected_mode[i]) for i in sorted(selected_mode)]
    if len(selected_mode) < n:
        lines.insert(
            0,
            f"*(Toplam {n} bölümden en yakın ve sahneyle en alakalı {len(selected_mode)} bölüm kronolojik sırayla dahil edildi.)*",
        )
    return "\n".join(lines), distinct_docs


JSON_ALERT_SCHEMA = (
    'Yalnızca geçerli JSON dizi döndür. Başka açıklama, markdown veya kod bloğu ekleme.\n'
    'Şema:\n'
    '[\n'
    '  {\n'
    '    "category": "Yazım" | "Karakter Sesi" | "Çelişki" | "Akış",\n'
    '    "severity": "high" | "medium" | "low",\n'
    '    "quote": "incelenen metinden BİREBİR alınmış 4-15 kelimelik kısa alıntı (üç nokta koyma)",\n'
    '    "reason": "kısa ve net Türkçe açıklama",\n'
    '    "suggestion": "metnin ruhuna uygun önerilen Türkçe alternatif"\n'
    '  }\n'
    ']\n'
    'Sorun yoksa yalnızca [] döndür.'
)


DEEP_CHECK_ALERT_SCHEMA = (
    'Yalnızca geçerli JSON dizi döndür. Başka açıklama, markdown veya kod bloğu ekleme.\n'
    'Şema:\n'
    '[\n'
    '  {\n'
    '    "category": "Çelişki" | "Karakter Sesi" | "Akış",\n'
    '    "severity": "high" | "medium",\n'
    '    "quote": "incelenen metinden BİREBİR alınmış 4-15 kelimelik kısa alıntı (üç nokta koyma)",\n'
    '    "reason": "dayanak referans/bölümü belirten kısa ve net Türkçe açıklama",\n'
    '    "suggestion": "quote alanından gerçekten farklı, somut ve metnin ruhuna uygun Türkçe alternatif"\n'
    '  }\n'
    ']\n'
    'Sorun yoksa yalnızca [] döndür.'
)


QUICK_CHECK_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["has_error", "alerts"],
    "properties": {
        "has_error": {"type": "boolean"},
        "alerts": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "severity", "quote", "reason", "suggestion"],
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["Yazım", "Karakter Sesi", "Çelişki", "Akış"],
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["high", "medium"],
                    },
                    "quote": {"type": "string"},
                    "reason": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
            },
        },
    },
}


CHAPTER_MEMORY_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "voice_profiles"],
    "properties": {
        "summary": {"type": "string"},
        "voice_profiles": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["speaker", "target", "address", "register"],
                "properties": {
                    "speaker": {"type": "string"},
                    "target": {"type": "string"},
                    "address": {
                        "type": "string",
                        "enum": ["sen", "siz", "değişken"],
                    },
                    "register": {"type": "string"},
                },
            },
        },
    },
}


def format_voice_profiles(profiles: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for p in profiles:
        if not isinstance(p, dict):
            continue
        speaker = str(p.get("speaker") or "").strip()
        target = str(p.get("target") or "").strip() or "genel"
        address = str(p.get("address") or "değişken").strip()
        register = str(p.get("register") or "").strip()
        if not speaker:
            continue
        line = f"- {speaker} → {target} [{address}]"
        if register:
            line += f": {register}"
        lines.append(line)
    return "\n".join(lines)


def build_quick_check_messages(
    target_text: str,
    context_before: list[str] | None = None,
    context_after: list[str] | None = None,
    chapter_title: str = "",
    voice_notes: str = "",
) -> list[dict[str, str]]:
    system_prompt = (
        "Sen Türkçe roman ve oyun senaryoları için son derece ölçülü ve güvenilir bir redaktörsün.\n"
        "ALTIN KURAL — SESSİZLİK VARSAYILANDIR: Edebi paragrafların büyük çoğunluğu sorunsuzdur ve "
        '{"has_error": false, "alerts": []} döndürmelidir. Emin değilsen sus. Stil, zevk, eş anlamlı, '
        "sıfat, bağlaç veya doğal konuşma dili tercihlerine ASLA karışma.\n\n"
        "Yalnızca tartışmasız, nesnel hataları şu 4 kategoride bildir:\n"
        "- Yazım: Sadece tartışmasız TDK imla/harf hatası, kesin bağlaç/ek (de/da, ki, mi) yazım yanlışı, "
        "özel ada gelen ekte eksik kesme işareti, kazara bitişik kelime tekrarı veya açık noktalama hatası. "
        "ÖNEMLİ: Özel ad olmayan cins isimlere ve fiillere gelen çekim, kip ve ek-fiil ekleri ASLA kesme "
        "işaretiyle ayrılmaz; var olmayan dil bilgisi kuralı uydurma.\n"
        "- Karakter Sesi: (1) Aynı konuşmacının aynı muhataba karşı yakın bağlama veya ses kartına açıkça "
        "ters düşen sen/siz hitap kırılması; VEYA (2) ses kartına ya da aynı konuşmacının hemen önceki repliğine "
        "keskin biçimde zıt düşen ağır ton/kayıt taşması (ör. resmî/disiplinli/soğuk bir karakterin dramatik "
        "gerekçe olmadan kaba sokak argosuna/laubaliliğe kayması ya da doğal/sert/gündelik konuşan bir karakterin "
        "durup dururken aşırı bürokratik dilekçe diline kayması). "
        "ÖNEMLİ: Karakterin kendi doğasına ve ses kartına uyan günlük konuşma dili, samimi veya sert karakter ağzı, "
        "devrik ve eksiltili diyalog cümleleri hata DEĞİLDİR; doğal diyaloğu resmileştirme veya yapaylaştırıp yeniden yazma.\n"
        "- Çelişki: Sadece paragraf içinde veya verilen yakın bağlama göre somut, tartışmasız mantık, bilgi, "
        "isim, sayı veya fizik çelişkisi. Aynı kişiye adıyla, soyadıyla, rütbesiyle veya lakabıyla hitap edilmesi isim çelişkisi DEĞİLDİR.\n"
        "- Akış: Sadece nesnel cümle yapısı bozukluğu (yüklemsiz/yarım kalmış bozuk cümle, açık özne-yüklem "
        "veya hal eki uyumsuzluğu, anlamı bozan kazara kelime tekrarı). Eş anlamlı kelime değişimi, "
        "bağlaç/zarf veya sıfat tercihi, üslup ve ritim yorumları yapma. Doğal Türkçe deyimler ve yerleşik konuşma kalıpları cümle bozukluğu DEĞİLDİR.\n\n"
        "ÖN KONTROL (her uyarı için zorunlu):\n"
        "1. quote alanı yalnızca HEDEF METİN içinde BİREBİR ve kesintisiz geçmelidir (bağlamdaki cümleden alıntı yapma, üç nokta ... ile metin atlama).\n"
        "2. suggestion alanı quote'tan gerçekten farklı, somut ve karakterin yerleşik sesine uygun bir düzeltme olmalıdır (aynı metni tekrarlama).\n"
        "3. Sadece \"high\" veya gerçekten nesnel \"medium\" hataları ekle; en fazla 3 uyarı.\n"
        "4. Hata yoksa has_error: false ve alerts: [] döndür.\n\n"
        "Yalnızca geçerli JSON nesnesi döndür; başka açıklama veya markdown ekleme:\n"
        '{"has_error": true|false, "alerts": [{"category": "Yazım"|"Karakter Sesi"|"Çelişki"|"Akış", '
        '"severity": "high"|"medium", "quote": "...", "reason": "...", "suggestion": "..."}]}'
    )

    clean_before = [ln.strip() for ln in (context_before or []) if ln and ln.strip()][-QUICK_CONTEXT_BEFORE_MAX:]
    clean_after = [ln.strip() for ln in (context_after or []) if ln and ln.strip()][:QUICK_CONTEXT_AFTER_MAX]

    before_str = "\n".join(clean_before) or "(yok)"
    after_str = "\n".join(clean_after) or "(yok)"
    voice_str = (voice_notes or "").strip() or "(yok)"
    chap_str = (chapter_title or "").strip() or "(bilinmiyor)"

    user_prompt = (
        f"Bölüm: {chap_str}\n"
        f"Karakter Ses Kartı (Hitap ve ağır ton/kayıt tutarlılığı için; karakterin doğal konuşma dilini resmileştirme):\n{voice_str}\n\n"
        f"--- ÖNCEKİ BAĞLAM (Sadece okuma referansı; bağlamdaki cümleler için uyarı üretme) ---\n{before_str}\n\n"
        f"--- İNCELENECEK HEDEF METİN ---\n{target_text.strip()}\n\n"
        f"--- SONRAKİ BAĞLAM (Sadece okuma referansı; bağlamdaki cümleler için uyarı üretme) ---\n{after_str}\n\n"
        'Yalnızca HEDEF METİN içinde tartışmasız, nesnel bir hata varsa bildir; temizse {"has_error": false, "alerts": []} döndür.'
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_chapter_memory_messages(
    chapter_title: str,
    chapter_text: str,
    prior_voice_notes: str = "",
) -> list[dict[str, str]]:
    trimmed = chapter_text.strip()
    if len(trimmed) > 12000:
        trimmed = trimmed[:8000] + "\n...\n" + trimmed[-3800:]

    system_prompt = (
        "Sen bir Türkçe roman/oyun senaryosu hafıza özetleyicisisin.\n"
        "Verilen bölümden yalnızca şu geçerli JSON nesnesini üret (ek metin yazma):\n"
        "{\n"
        '  "summary": "Bu bölümde gerçekleşen temel olaylar, mekânlar, zaman, eşyalar/güç kuralları (max 6 kısa madde, Türkçe).",\n'
        '  "voice_profiles": [\n'
        '    {"speaker": "Konuşmacı", "target": "Muhatap veya genel", "address": "sen" | "siz" | "değişken", "register": "kısa ve net ton/kayıt tanımı"}\n'
        "  ]\n"
        "}\n"
        "KURALLAR:\n"
        "- Her önemli konuşmacı-muhatap çifti için hitap biçimini ('sen', 'siz' veya gerçekten iki biçimi de düzenli kullanıyorsa 'değişken') net yaz.\n"
        "- register alanında konuşmacının metindeki gerçek dil düzeyini nesnel olarak belirt (resmî, ölçülü/temiz, gündelik/samimi veya karakter doğal olarak kullanıyorsa sert/argo/küfürlü); karakterin yerleşik sertliğini yumuşatıp gizleme.\n"
        "- YERLEŞİK SES KORUMASI: Önceki bölüm ses profili verilmişse veya bölüm içinde bir karakterin baskın üslubuna açıkça aykırı düşen tekil/sırıtkan replikler varsa, o aykırı replikleri karakterin olağan ağzı gibi kaydetme; yerleşik ve baskın konuşma kaydını koru."
    )
    prior_str = (prior_voice_notes or "").strip()
    prior_block = (
        f"Önceki Bölümlerden Yerleşik Ses Profilleri (süreklilik referansı):\n{prior_str}\n\n"
        if prior_str
        else ""
    )
    user_prompt = f"Bölüm Başlığı: {chapter_title}\n\n{prior_block}Bölüm Metni:\n{trimmed}"
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_deep_check_prompt(
    scene_text: str,
    chapter_title: str,
    references: list[dict[str, Any]],
    chapter_summaries: list[dict[str, Any]],
    related_paragraphs: list[dict[str, Any]],
    max_chars: int = 55000,
    active_chapter_index: int | None = None,
) -> tuple[str, str]:
    """Derin evren & çelişki kontrolü için ~15K token tavanlı (55.000 krk) dengeli RAG prompt'u üretir."""
    system_prompt = (
        "Sen Türkçe oyun senaryosu ve roman evreni için kıdemli süreklilik (continuity) editörüsün. "
        "Görevin yalnızca GERÇEK ve ÖNEMLİ:\n"
        "- Çelişki: olay sırası, tarih/zaman, mekân/mesafe, fizik veya güç kuralı, ölü/kayıp karakter/eşya çelişkileri.\n"
        "- Karakter Sesi: karakterin temel motivasyonu, bilgisi, geçmişi veya hitap/kişilik kırılmaları. "
        "ÖNEMLİ: Karakterin kendi doğasına, yaşına, duygusal anına veya samimi ortamına uyan sert, alaycı, "
        "gündelik veya argo konuşma dili hata DEĞİLDİR; yalnızca karakterin yerleşik kişiliği ve kayıt seviyesiyle "
        "açıkça çelişen belirgin kırılmaları (ör. resmî/soğuk bir karakterin gerekçesiz sokak argosuna ya da "
        "doğal/samimi bir karakterin yapay bürokratik dile kayması gibi) bildir.\n"
        "KRONOLOJİ KURALI: İncelenen sahne kendi bölümünün zaman diliminde geçer. İncelenen bölümden SONRAKİ "
        "bölümlerde veya ileri dönemlerde yaşanacak olayları (sonradan ölen/değişen karakterler, sonradan "
        "kırılan/kaybolan eşyalar vb.) bu erken sahneyle çelişki olarak ASLA raporlama.\n"
        "Küçük yazım/virgül hatalarını raporlama. Dayanağını reason alanında kısa ve net belirt "
        "(hangi referans/bölümle çeliştiğini yaz). quote alanı İNCELENEN MEVCUT SAHNE içinden birebir alıntı olmalıdır.\n\n"
        + DEEP_CHECK_ALERT_SCHEMA
    )

    overhead = 1500
    content_budget = max(12000, max_chars - overhead)
    # Bütçe dağılımı: ~%40 referans chunk'ları, ~%30 bölüm özetleri, ~%15 FTS5 eski paragraflar, ~%15 mevcut sahne
    ref_budget = int(content_budget * 0.40)
    sum_budget = int(content_budget * 0.30)
    rel_budget = int(content_budget * 0.15)
    scene_budget = int(content_budget * 0.15)

    scene_block = scene_text.strip()
    if len(scene_block) > scene_budget:
        scene_block = scene_block[:scene_budget]

    ref_parts: list[str] = []
    used_ref = 0
    for ref in references:
        title = ref.get("doc_title") or ref.get("title") or ref.get("name") or "Kaynak"
        heading = (ref.get("heading") or "").strip()
        chunk_idx = ref.get("chunk_index")
        text = (ref.get("text") or "").strip()
        if not text:
            continue
        if chunk_idx is not None:
            header = f"### [{title} · Parça #{int(chunk_idx) + 1}{f' ({heading})' if heading else ''}]\n"
        else:
            header = f"### [{title}]\n"
        remaining = ref_budget - used_ref
        if remaining <= len(header) + 80:
            break
        avail = remaining - len(header)
        snippet = text if len(text) <= avail else text[:avail].rstrip() + "\n...[kısaltıldı]"
        block = f"{header}{snippet}"
        ref_parts.append(block)
        used_ref += len(block) + 2

    # Kronoloji güvenliği: aktif bölüm dizini biliniyorsa tek belgeli özet listesinde aktif ve sonraki bölümleri dışarıda tut
    filtered_summaries = chapter_summaries
    if active_chapter_index is not None:
        doc_keys = {_doc_label(ch) for ch in chapter_summaries if _doc_label(ch)}
        if len(doc_keys) <= 1:
            filtered_summaries = [
                ch
                for ch in chapter_summaries
                if ch.get("chapter_index") is None or int(ch["chapter_index"]) < int(active_chapter_index)
            ]

    sums_str, sum_docs = _select_chapter_summaries_for_budget(
        scene_text=scene_block,
        chapter_title=chapter_title,
        chapter_summaries=filtered_summaries,
        sum_budget=sum_budget,
        active_chapter_index=active_chapter_index,
    )

    rel_doc_labels = [_doc_label(p) for p in related_paragraphs if _doc_label(p)]
    distinct_rel_docs = list(dict.fromkeys(rel_doc_labels))
    multi_rel_doc = len(distinct_rel_docs) > 1

    rel_parts: list[str] = []
    used_rel = 0
    for p in related_paragraphs:
        ch_title = p.get("chapter_title") or "Bölüm"
        d_label = _doc_label(p)
        loc = f"{d_label} · {ch_title}" if (multi_rel_doc and d_label) else ch_title
        p_txt = (p.get("text") or "").strip()
        line = f"- [{loc} #{p.get('para_index', '?')}]: {p_txt}"
        if used_rel + len(line) + 1 > rel_budget:
            break
        rel_parts.append(line)
        used_rel += len(line) + 1

    refs_str = "\n\n".join(ref_parts) if ref_parts else "(Tikli referans kaynak veya eşleşen parça yok)"
    rels_str = "\n".join(rel_parts) if rel_parts else "(Eşleşen eski paragraf yok)"
    sum_heading_suffix = f" ({sum_docs[0]})" if len(sum_docs) == 1 else ""
    rel_heading_suffix = f" · {distinct_rel_docs[0]}" if len(distinct_rel_docs) == 1 else ""

    user_prompt = (
        f"## 1. SEÇİLİ REFERANS KAYNAKLAR (FTS5 İlgili Parçalar)\n{refs_str}\n\n"
        f"## 2. GÜNCEL BÖLÜM ÖZETLERİ{sum_heading_suffix}\n{sums_str}\n\n"
        f"## 3. ALAKALI ESKİ PARAGRAFLAR (FTS5{rel_heading_suffix})\n{rels_str}\n\n"
        f"## 4. İNCELENEN MEVCUT SAHNE ({chapter_title or 'Aktif Sahne'})\n{scene_block}\n\n"
        "Mevcut sahneyi yukarıdaki tüm gerçeklerle karşılaştır ve yalnızca gerçek çelişki veya büyük karakter kırılmalarını JSON dizisi olarak döndür."
    )
    return system_prompt, user_prompt
