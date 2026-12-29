from __future__ import annotations

from typing import Any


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
        "- Karakter Sesi: Sadece aynı konuşmacının aynı kişiye karşı hemen önceki/sonraki bağlama veya ses "
        "kartına açıkça ters düşen sen/siz hitap kırılması. "
        "ÖNEMLİ: Günlük konuşma dili, samimi veya sert karakter ağzı, devrik ve eksiltili diyalog cümleleri "
        "hata DEĞİLDİR; diyaloğu resmileştirme veya yapaylaştırıp yeniden yazma.\n"
        "- Çelişki: Sadece paragraf içinde veya verilen yakın bağlama göre somut, tartışmasız mantık, bilgi, "
        "isim, sayı veya fizik çelişkisi.\n"
        "- Akış: Sadece nesnel cümle yapısı bozukluğu (yüklemsiz/yarım kalmış bozuk cümle, açık özne-yüklem "
        "veya hal eki uyumsuzluğu, anlamı bozan kazara kelime tekrarı). Eş anlamlı kelime değişimi, "
        "bağlaç/zarf veya sıfat tercihi, üslup ve ritim yorumları yapma.\n\n"
        "ÖN KONTROL (her uyarı için zorunlu):\n"
        "1. quote alanı yalnızca HEDEF METİN içinde BİREBİR ve kesintisiz geçmelidir (bağlamdaki cümleden alıntı yapma, üç nokta ... ile metin atlama).\n"
        "2. suggestion alanı quote'tan gerçekten farklı, somut bir düzeltme olmalıdır (aynı metni tekrarlama).\n"
        "3. Sadece \"high\" veya gerçekten nesnel \"medium\" hataları ekle; en fazla 3 uyarı.\n"
        "4. Hata yoksa has_error: false ve alerts: [] döndür.\n\n"
        "Yalnızca geçerli JSON nesnesi döndür; başka açıklama veya markdown ekleme:\n"
        '{"has_error": true|false, "alerts": [{"category": "Yazım"|"Karakter Sesi"|"Çelişki"|"Akış", '
        '"severity": "high"|"medium", "quote": "...", "reason": "...", "suggestion": "..."}]}'
    )

    clean_before = [ln.strip() for ln in (context_before or []) if ln and ln.strip()][-2:]
    clean_after = [ln.strip() for ln in (context_after or []) if ln and ln.strip()][:2]

    before_str = "\n".join(clean_before) or "(yok)"
    after_str = "\n".join(clean_after) or "(yok)"
    voice_str = (voice_notes or "").strip() or "(yok)"
    chap_str = (chapter_title or "").strip() or "(bilinmiyor)"

    user_prompt = (
        f"Bölüm: {chap_str}\n"
        f"Karakter Ses Kartı (Yalnızca açık sen/siz hitap kırılmalarını kontrol için; doğal konuşma dilini resmileştirme):\n{voice_str}\n\n"
        f"--- ÖNCEKİ BAĞLAM (Sadece okuma referansı; bağlamdaki cümleler için uyarı üretme) ---\n{before_str}\n\n"
        f"--- İNCELENECEK HEDEF METİN ---\n{target_text.strip()}\n\n"
        f"--- SONRAKİ BAĞLAM (Sadece okuma referansı; bağlamdaki cümleler için uyarı üretme) ---\n{after_str}\n\n"
        'Yalnızca HEDEF METİN içinde tartışmasız, nesnel bir hata varsa bildir; temizse {"has_error": false, "alerts": []} döndür.'
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_chapter_memory_messages(chapter_title: str, chapter_text: str) -> list[dict[str, str]]:
    trimmed = chapter_text.strip()
    if len(trimmed) > 12000:
        trimmed = trimmed[:8000] + "\n...\n" + trimmed[-3800:]

    system_prompt = (
        "Sen bir Türkçe roman/oyun senaryosu hafıza özetleyicisisin. "
        "Verilen bölümden yalnızca şu geçerli JSON nesnesini üret (ek metin yazma):\n"
        '{\n'
        '  "summary": "Bu bölümde gerçekleşen temel olaylar, mekânlar, zaman, eşyalar/güç kuralları (max 6 kısa madde, Türkçe).",\n'
        '  "voice_notes": "Konuşan karakterlerin güncel hitap (sen/siz), ton ve örnek ağız özellikleri (kısa, Türkçe)."\n'
        '}'
    )
    user_prompt = f"Bölüm Başlığı: {chapter_title}\n\nBölüm Metni:\n{trimmed}"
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
) -> tuple[str, str]:
    """Derin evren & çelişki kontrolü için ~15K token tavanlı (55.000 krk) dengeli RAG prompt'u üretir."""
    system_prompt = (
        "Sen Türkçe oyun senaryosu ve roman evreni için kıdemli süreklilik (continuity) editörüsün. "
        "Görevin yalnızca GERÇEK ve ÖNEMLİ:\n"
        "- Çelişki: olay sırası, tarih/zaman, mekân/mesafe, fizik veya güç kuralı, ölü/kayıp karakter/eşya çelişkileri.\n"
        "- Karakter Sesi: karakterin temel motivasyonu, bilgisi, geçmişi veya hitap/kişilik kırılmaları.\n"
        "Küçük yazım/virgül hatalarını raporlama. Dayanağını reason alanında kısa ve net belirt "
        "(hangi referans/bölümle çeliştiğini yaz). quote alanı İNCELENEN MEVCUT SAHNE içinden birebir alıntı olmalıdır.\n\n"
        + JSON_ALERT_SCHEMA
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

    sum_parts: list[str] = []
    used_sum = 0
    for ch in chapter_summaries:
        summary = (ch.get("live_summary") or "").strip()
        voice = (ch.get("voice_notes") or "").strip()
        if not summary and not voice:
            continue
        line = f"- **{ch.get('title', 'Bölüm')}**: {summary}"
        if voice:
            line += f" | Ses: {voice}"
        if used_sum + len(line) + 1 > sum_budget:
            break
        sum_parts.append(line)
        used_sum += len(line) + 1

    rel_parts: list[str] = []
    used_rel = 0
    for p in related_paragraphs:
        ch_title = p.get("chapter_title") or "Bölüm"
        p_txt = (p.get("text") or "").strip()
        line = f"- [{ch_title} #{p.get('para_index', '?')}]: {p_txt}"
        if used_rel + len(line) + 1 > rel_budget:
            break
        rel_parts.append(line)
        used_rel += len(line) + 1

    refs_str = "\n\n".join(ref_parts) if ref_parts else "(Tikli referans kaynak veya eşleşen parça yok)"
    sums_str = "\n".join(sum_parts) if sum_parts else "(Henüz bölüm özeti üretilmedi)"
    rels_str = "\n".join(rel_parts) if rel_parts else "(Eşleşen eski paragraf yok)"

    user_prompt = (
        f"## 1. SEÇİLİ REFERANS KAYNAKLAR (FTS5 İlgili Parçalar)\n{refs_str}\n\n"
        f"## 2. GÜNCEL BÖLÜM ÖZETLERİ\n{sums_str}\n\n"
        f"## 3. ALAKALI ESKİ PARAGRAFLAR (FTS5)\n{rels_str}\n\n"
        f"## 4. İNCELENEN MEVCUT SAHNE ({chapter_title or 'Aktif Sahne'})\n{scene_block}\n\n"
        "Mevcut sahneyi yukarıdaki tüm gerçeklerle karşılaştır ve yalnızca gerçek çelişki veya büyük karakter kırılmalarını JSON dizisi olarak döndür."
    )
    return system_prompt, user_prompt
