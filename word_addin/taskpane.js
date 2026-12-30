/* Word Editor Companion — Office.js Taskpane İstemcisi */
(() => {
  "use strict";

  const API_BASE = window.location.origin;
  const WS_URL = (window.location.protocol === "https:" ? "wss://" : "ws://") + window.location.host + "/ws";

  let isOfficeHost = false;
  let ws = null;
  let wsReconnectTimer = null;
  let idleTimer = null;
  let pollTimer = null;

  let currentAlerts = [];
  let appSettings = {
    auto_ctrl_s: true,
    auto_idle_8s: true,
    idle_seconds: 8,
    gemini_model: "gemini-4-neon",
    llama_url: "http://127.0.0.1:8080",
    deep_check_max_context_chars: 55000,
  };
  let lastDeepContextStats = null;
  let lastSeenCursorHash = "";
  let lastCheckedCursorHash = "";

  const $ = (id) => document.getElementById(id);

  function simpleHash(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(16);
  }

  function showToast(msg, kind = "info", ms = 3800) {
    const el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.className = "toast " + (kind === "error" ? "error" : kind === "ok" ? "ok" : "");
    if (ms > 0) {
      window.setTimeout(() => el.classList.add("hidden"), ms);
    }
  }

  async function apiFetch(path, options = {}) {
    const res = await fetch(API_BASE + path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // --- Durum Çubuğu ---
  function updateLlamaStatus(llama) {
    const pill = $("llama-pill");
    const label = $("llama-label");
    if (!pill || !label) return;
    if (llama && llama.online) {
      pill.className = "pill pill-on";
      label.textContent = "Hazır";
    } else {
      pill.className = "pill pill-off";
      label.textContent = "Kapalı";
    }
  }

  function updateIndexStatus(state) {
    const pill = $("index-pill");
    const label = $("index-label");
    if (!pill || !label) return;
    label.textContent = state || "Güncel";
    pill.className = "pill " + (state && state.includes("Güncelleniyor") ? "pill-busy" : "pill-ok");
  }

  function updateTokenUsage(usage) {
    const el = $("token-stats");
    if (!el || !usage) return;
    const inp = Number(usage.input_tokens || 0).toLocaleString("tr-TR");
    const out = Number(usage.output_tokens || 0).toLocaleString("tr-TR");
    const calls = Number(usage.call_count || 0);
    el.textContent = `${inp}↑ / ${out}↓ · ${calls} çağrı`;
  }

  function updateBudgetHint(lastStats = null) {
    if (lastStats && lastStats.prompt_chars) {
      lastDeepContextStats = lastStats;
    }
    const maxChars = Number(appSettings.deep_check_max_context_chars || 55000);
    const capK = Math.round(maxChars / 3600);
    const hintEl = $("deep-budget-hint");
    const settingsEl = $("deep-budget-settings-info");
    const stats = lastDeepContextStats;

    if (stats && stats.prompt_chars) {
      const promptChars = Number(stats.prompt_chars).toLocaleString("tr-TR");
      const estTok = Number(stats.estimated_tokens || Math.round(stats.prompt_chars / 3.6)).toLocaleString("tr-TR");
      const maxStr = maxChars.toLocaleString("tr-TR");
      const msg = `Son Derin Kontrol: ~${estTok} token (${promptChars}/${maxStr} krk · ~${capK}K tavan)`;
      if (hintEl) hintEl.textContent = msg;
      if (settingsEl) {
        settingsEl.textContent = `${msg} · %40 referans RAG, %30 özet, %15 FTS5, %15 sahne`;
      }
    } else {
      const maxStr = maxChars.toLocaleString("tr-TR");
      if (hintEl) {
        hintEl.textContent = `Tahmini Derin Kontrol bütçesi: ~${capK}K token tavanı (${maxStr} krk)`;
      }
      if (settingsEl) {
        settingsEl.textContent = `Derin Kontrol bütçesi: ${maxStr} krk (~${capK}K token tavanı · %40 referans RAG, %30 özet, %15 FTS5, %15 sahne)`;
      }
    }
  }

  // --- Sekmeler ---
  function initTabs() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === btn));
        document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + target));
      });
    });
  }

  // --- Uyarı Kartları ---
  function categoryClass(cat) {
    const c = (cat || "").toLocaleLowerCase("tr-TR");
    if (c.includes("yazım") || c.includes("yazim")) return "cat-yazim";
    if (c.includes("karakter")) return "cat-karakter";
    if (c.includes("çelişki") || c.includes("celiski")) return "cat-celiski";
    return "cat-akis";
  }

  function sourceLabel(src) {
    if (src === "ctrl_s") return "Ctrl+S";
    if (src === "deep") return "Derin Kontrol";
    if (src === "quick") return "Hızlı Kontrol";
    return "";
  }

  function renderAlerts() {
    const list = $("alerts-list");
    const badge = $("alert-count-badge");
    if (badge) badge.textContent = String(currentAlerts.length);
    if (!list) return;

    if (!currentAlerts.length) {
      list.innerHTML = `
        <div class="empty-state">
          Henüz uyarı yok.<br />
          <span>Kaydettiğinizde (Ctrl+S), 8 sn beklediğinizde veya butonlarla kontrol başlattığınızda öneriler burada görünür.</span>
        </div>`;
      return;
    }

    list.innerHTML = "";
    currentAlerts.forEach((alert, idx) => {
      const card = document.createElement("article");
      const sev = ["high", "medium", "low"].includes(alert.severity) ? alert.severity : "medium";
      card.className = `alert-card sev-${sev}`;

      const head = document.createElement("div");
      head.className = "alert-head";
      const tag = document.createElement("span");
      tag.className = "cat-tag " + categoryClass(alert.category);
      tag.textContent = alert.category || "Akış";
      const src = document.createElement("span");
      src.className = "alert-source";
      src.textContent = sourceLabel(alert.source) + (alert.chapter_title ? ` · ${alert.chapter_title}` : "");
      head.append(tag, src);
      card.appendChild(head);

      if (alert.quote) {
        const q = document.createElement("blockquote");
        q.className = "alert-quote";
        q.textContent = `“${alert.quote}”`;
        card.appendChild(q);
      }

      if (alert.reason) {
        const r = document.createElement("p");
        r.className = "alert-reason";
        r.textContent = alert.reason;
        card.appendChild(r);
      }

      if (alert.suggestion) {
        const s = document.createElement("p");
        s.className = "alert-suggestion";
        s.textContent = `Öneri: ${alert.suggestion}`;
        card.appendChild(s);
      }

      const actions = document.createElement("div");
      actions.className = "alert-actions";

      const btnComment = document.createElement("button");
      btnComment.textContent = "Yorum Ekle";
      btnComment.addEventListener("click", () => addWordComment(alert));

      const btnGo = document.createElement("button");
      btnGo.textContent = "Satıra Git";
      btnGo.addEventListener("click", () => goToQuote(alert.quote));

      const btnIgnore = document.createElement("button");
      btnIgnore.textContent = "Yoksay";
      btnIgnore.addEventListener("click", () => ignoreAlert(alert, idx));

      actions.append(btnComment, btnGo, btnIgnore);
      card.appendChild(actions);
      list.appendChild(card);
    });
  }

  function mergeAlerts(newAlerts, replaceMode = false) {
    if (replaceMode) {
      currentAlerts = [...newAlerts];
    } else {
      const seen = new Set(currentAlerts.map((a) => `${a.paragraph_hash}|${a.signature}`));
      const merged = [...currentAlerts];
      for (const a of newAlerts) {
        const key = `${a.paragraph_hash}|${a.signature}`;
        if (!seen.has(key)) {
          seen.add(key);
          merged.unshift(a);
        }
      }
      currentAlerts = merged.slice(0, 60);
    }
    renderAlerts();
  }

  // --- Office.js Yardımcıları (Metni Bozmadan) ---
  function prepareSearchSnippet(rawQuote) {
    let q = (rawQuote || "").replace(/\s+/g, " ").trim();
    q = q.replace(/^[“"']+|[”"']+$/g, "").trim();
    if (!q) return "";
    // Word body.search() 255 karakter sınırına karşı güvenli kısaltma
    if (q.length > 200) {
      q = q.slice(0, 200);
      const sp = q.lastIndexOf(" ");
      if (sp > 60) q = q.slice(0, sp);
    }
    return q;
  }

  async function findQuoteRange(context, quote) {
    const snippet = prepareSearchSnippet(quote);
    if (!snippet) return null;
    const candidates = [snippet];
    // Uzun alıntı bulunamazsa ilk 6 kelimelik parçayı dene
    const words = snippet.split(/\s+/);
    if (words.length > 6) {
      candidates.push(words.slice(0, 6).join(" "));
    }
    // Akıllı tırnak varyasyonu
    if (snippet.includes("'")) {
      candidates.push(snippet.replace(/'/g, "’"));
    }

    for (const c of candidates) {
      const results = context.document.body.search(c, { matchCase: false });
      results.load("items");
      await context.sync();
      if (results.items && results.items.length > 0) {
        return results.items[0];
      }
    }
    return null;
  }

  async function addWordComment(alert) {
    if (!isOfficeHost || typeof Word === "undefined") {
      showToast("Bu aksiyon Microsoft Word içinde çalışır.", "info");
      return;
    }
    try {
      await Word.run(async (context) => {
        const range = await findQuoteRange(context, alert.quote);
        const commentText =
          `[Editör · ${alert.category}] ${alert.reason}` +
          (alert.suggestion ? `\nÖneri: ${alert.suggestion}` : "");
        if (range) {
          range.insertComment(commentText);
          await context.sync();
          showToast("Yorum balonu eklendi.", "ok");
        } else {
          const sel = context.document.getSelection();
          sel.insertComment(commentText);
          await context.sync();
          showToast("Alıntı birebir eşleşmedi; yorum seçili/imleç satırına eklendi.", "info");
        }
      });
    } catch (err) {
      showToast("Yorum eklenemedi: " + (err.message || err), "error");
    }
  }

  async function goToQuote(quote) {
    if (!isOfficeHost || typeof Word === "undefined") {
      showToast("Satıra Git aksiyonu Word içinde çalışır.", "info");
      return;
    }
    try {
      await Word.run(async (context) => {
        const range = await findQuoteRange(context, quote);
        if (range) {
          range.select();
          await context.sync();
        } else {
          showToast("İlgili alıntı belgede bulunamadı.", "error");
        }
      });
    } catch (err) {
      showToast("Satıra gidilemedi: " + (err.message || err), "error");
    }
  }

  async function ignoreAlert(alert, idx) {
    try {
      await apiFetch("/api/alerts/ignore", {
        method: "POST",
        body: JSON.stringify({
          paragraph_hash: alert.paragraph_hash || "",
          signature: alert.signature || "",
          quote: alert.quote || "",
          category: alert.category || "",
        }),
      });
      currentAlerts.splice(idx, 1);
      renderAlerts();
      showToast("Uyarı yoksayıldı.", "ok", 2200);
    } catch (err) {
      showToast("Yoksayılamadı: " + err.message, "error");
    }
  }

  async function readSelectionWithContext(radius = 5) {
    if (!isOfficeHost || typeof Word === "undefined") {
      return null;
    }
    return Word.run(async (context) => {
      const sel = context.document.getSelection();
      sel.load("text");
      const selParas = sel.paragraphs;
      selParas.load("items");
      await context.sync();

      if (!selParas.items || selParas.items.length === 0) {
        return null;
      }
      const firstP = selParas.items[0];
      const lastP = selParas.items[selParas.items.length - 1];
      firstP.load("text");
      lastP.load("text");
      await context.sync();

      const selectedText = (sel.text || "").trim();
      let targetText = selectedText;
      if (!targetText) {
        targetText = (firstP.text || "").trim();
      }
      if (!targetText) return null;

      // ±radius paragraf bağlamı (getPreviousOrNullObject / getNextOrNullObject ile hızlı)
      const beforeNodes = [];
      let prevCursor = firstP;
      for (let i = 0; i < radius; i++) {
        const prev = prevCursor.getPreviousOrNullObject();
        prev.load(["isNullObject", "text"]);
        await context.sync();
        if (prev.isNullObject) break;
        const txt = (prev.text || "").trim();
        if (txt) beforeNodes.unshift(txt);
        prevCursor = prev;
      }

      const afterNodes = [];
      let nextCursor = lastP;
      for (let i = 0; i < radius; i++) {
        const nxt = nextCursor.getNextOrNullObject();
        nxt.load(["isNullObject", "text"]);
        await context.sync();
        if (nxt.isNullObject) break;
        const txt = (nxt.text || "").trim();
        if (txt) afterNodes.push(txt);
        nextCursor = nxt;
      }

      return {
        targetText,
        contextBefore: beforeNodes,
        contextAfter: afterNodes,
      };
    });
  }

  // --- Mod B: Hızlı Kontrol & 8sn Boşta Kalma ---
  const CHAPTER_HEADING_JS_RE =
    /^\s*(?:(?:ACT|BÖLÜM|BOLUM|PERDE|KISIM|SAHNE|CHAPTER|EPISODE|PROLOG|EPİLOG|EPILOG|AÇILIŞ|ACILIS)\b|(?:[IVXLCDM]{1,6})\s*[\.\-—:]\s*\S+)/i;

  function detectChapterTitle(lines) {
    if (!Array.isArray(lines)) return "";
    for (let i = lines.length - 1; i >= 0; i--) {
      const t = String(lines[i] || "").trim();
      if (!t || t.length > 140) continue;
      if (CHAPTER_HEADING_JS_RE.test(t) && t.split(/\s+/).length <= 14 && !/[.!?…]$/.test(t)) {
        return t;
      }
    }
    return "";
  }

  async function runQuickCheck({ force = false, quiet = false } = {}) {
    if (!isOfficeHost) {
      if (!quiet) showToast("Word dışında çalışıyorsunuz; seçimi Word üzerinden okuyabilirim.", "info");
      return;
    }
    const btn = $("btn-check-selection");
    if (!quiet && btn) btn.disabled = true;
    const meta = $("check-meta");
    if (meta) meta.textContent = "Yerel kontrol çalışıyor...";

    try {
      const ctx = await readSelectionWithContext(5);
      if (!ctx || !ctx.targetText || ctx.targetText.length < 8) {
        if (meta) meta.textContent = "Hazır";
        return;
      }
      const h = simpleHash(ctx.targetText);
      if (!force && h === lastCheckedCursorHash) {
        if (meta) meta.textContent = "Aynı metin (atlandı)";
        return;
      }

      const detectedChapter = detectChapterTitle([...(ctx.contextBefore || []), ctx.targetText]);
      const res = await apiFetch("/api/check/quick", {
        method: "POST",
        body: JSON.stringify({
          target_text: ctx.targetText,
          context_before: ctx.contextBefore,
          context_after: ctx.contextAfter,
          chapter_title: detectedChapter,
          force,
        }),
      });
      lastCheckedCursorHash = h;

      if (!res.ok) {
        if (!quiet) showToast(res.error || "Yerel kontrol başarısız.", "error");
        if (meta) meta.textContent = res.error || "llama-server kapalı";
        return;
      }

      if (res.alerts && res.alerts.length > 0) {
        mergeAlerts(res.alerts, false);
        if (meta) meta.textContent = `${res.alerts.length} uyarı (${res.cached ? "önbellek" : "yeni"})`;
      } else {
        if (meta) meta.textContent = "Sorun bulunmadı";
        if (!quiet) showToast("Bu paragrafta önemli sorun bulunmadı.", "ok", 2500);
      }
    } catch (err) {
      if (!quiet) showToast("Kontrol hatası: " + err.message, "error");
      if (meta) meta.textContent = "Hata";
    } finally {
      if (!quiet && btn) btn.disabled = false;
    }
  }

  function resetIdleTimer() {
    if (idleTimer) {
      window.clearTimeout(idleTimer);
      idleTimer = null;
    }
    if (!appSettings.auto_idle_8s || !isOfficeHost) return;
    const waitMs = Math.max(2000, Number(appSettings.idle_seconds || 8) * 1000);
    idleTimer = window.setTimeout(() => {
      runQuickCheck({ force: false, quiet: true });
    }, waitMs);
  }

  function startCursorWatcher() {
    if (!isOfficeHost || typeof Office === "undefined") return;
    try {
      Office.context.document.addHandlerAsync(
        Office.EventType.DocumentSelectionChanged,
        () => resetIdleTimer()
      );
    } catch (_) {}

    // Aynı paragrafta yazarken DocumentSelectionChanged tetiklenmediği için hafif metin hash kontrolü
    if (pollTimer) window.clearInterval(pollTimer);
    pollTimer = window.setInterval(async () => {
      if (!appSettings.auto_idle_8s) return;
      try {
        await Word.run(async (context) => {
          const sel = context.document.getSelection();
          const paras = sel.paragraphs;
          paras.load("items");
          await context.sync();
          if (!paras.items || !paras.items.length) return;
          const p = paras.items[0];
          p.load("text");
          await context.sync();
          const h = simpleHash((p.text || "").trim());
          if (h && h !== lastSeenCursorHash) {
            lastSeenCursorHash = h;
            resetIdleTimer();
          }
        });
      } catch (_) {}
    }, 2000);
  }

  // --- Mod C: Derin Evren & Çelişki Kontrolü (Yalnızca Manuel) ---
  async function runDeepCheck() {
    if (!isOfficeHost) {
      showToast("Derin Kontrol Word içindeki aktif sahneyi inceler.", "info");
      return;
    }
    const btn = $("btn-deep-check");
    const meta = $("check-meta");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "İnceleniyor...";
    }
    if (meta) meta.textContent = "Google AI Studio derin analiz...";

    try {
      const ctx = await readSelectionWithContext(8);
      if (!ctx || !ctx.targetText) {
        showToast("Önce incelenecek bir sahne seçin veya imleci sahneye koyun.", "info");
        return;
      }
      const sceneParts = [...ctx.contextBefore, ctx.targetText, ...ctx.contextAfter];
      const sceneText = sceneParts.join("\n\n").trim();
      const detectedChapter = detectChapterTitle(sceneParts);
      const chosenModel = $("gemini-model-select")?.value || appSettings.gemini_model;

      const res = await apiFetch("/api/check/deep", {
        method: "POST",
        body: JSON.stringify({
          scene_text: sceneText,
          chapter_title: detectedChapter,
          model: chosenModel,
        }),
      });

      if (res.usage) updateTokenUsage(res.usage);

      if (!res.ok) {
        showToast(res.error || "Derin Kontrol başarısız.", "error", 6000);
        if (meta) meta.textContent = "Derin Kontrol hatası";
        return;
      }

      const alerts = res.alerts || [];
      mergeAlerts(alerts, false);
      const stats = res.context_stats || {};
      updateBudgetHint(stats);
      const callTok = res.call_tokens || {};
      const chunkPart = stats.reference_chunk_count ? `/${stats.reference_chunk_count} parça` : "";
      const infoText =
        `${alerts.length} bulgu · ${stats.reference_count || 0} kaynak${chunkPart} · ` +
        `${stats.related_paragraph_count || 0} FTS5 · ${callTok.input_tokens || 0}↑/${callTok.output_tokens || 0}↓`;
      if (meta) meta.textContent = infoText;
      showToast(alerts.length ? `Derin Kontrol tamamlandı: ${alerts.length} uyarı.` : "Derin Kontrol: çelişki bulunmadı.", "ok");

      // Uyarılar sekmesine geç
      document.querySelector('.tab[data-tab="alerts"]')?.click();
    } catch (err) {
      showToast("Derin Kontrol hatası: " + err.message, "error", 6000);
      if (meta) meta.textContent = "Hata";
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Derin Kontrol";
      }
    }
  }

  // --- Kaynaklar Sekmesi ---
  function renderWorkingFiles(files) {
    const box = $("working-files-list");
    if (!box) return;
    if (!files || !files.length) {
      box.innerHTML = `<div class="meta-text">Henüz çalışma .docx dosyası eklenmedi.</div>`;
      return;
    }
    box.innerHTML = "";
    files.forEach((f) => {
      const row = document.createElement("div");
      row.className = "source-item" + (f.is_active ? " active-doc" : "");

      const left = document.createElement("div");
      left.className = "source-left";
      const meta = document.createElement("div");
      meta.className = "source-meta";
      const name = document.createElement("div");
      name.className = "source-name";
      name.textContent = (f.is_active ? "★ " : "") + f.name;
      name.title = f.path;
      const sub = document.createElement("div");
      sub.className = "source-sub";
      sub.textContent = f.exists
        ? `${f.chapters || 0} bölüm · ${f.paragraphs || 0} paragraf`
        : "Dosya bulunamadı";
      meta.append(name, sub);
      left.appendChild(meta);

      const btns = document.createElement("div");
      btns.className = "source-btns";
      if (!f.is_active) {
        const actBtn = document.createElement("button");
        actBtn.className = "icon-btn";
        actBtn.textContent = "Aktif";
        actBtn.addEventListener("click", async () => {
          await apiFetch("/api/working-files/active", {
            method: "PUT",
            body: JSON.stringify({ path: f.path }),
          });
          await loadState();
        });
        btns.appendChild(actBtn);
      }
      const delBtn = document.createElement("button");
      delBtn.className = "icon-btn danger";
      delBtn.textContent = "Sil";
      delBtn.addEventListener("click", async () => {
        await apiFetch("/api/working-files?path=" + encodeURIComponent(f.path), { method: "DELETE" });
        await loadState();
      });
      btns.appendChild(delBtn);

      row.append(left, btns);
      box.appendChild(row);
    });
  }

  function renderReferences(refs) {
    const box = $("ref-files-list");
    if (!box) return;
    if (!refs || !refs.length) {
      box.innerHTML = `<div class="meta-text">Henüz referans kaynak eklenmedi (.docx, .md, .html, .txt).</div>`;
      return;
    }
    box.innerHTML = "";
    refs.forEach((r) => {
      const row = document.createElement("div");
      row.className = "source-item";

      const left = document.createElement("div");
      left.className = "source-left";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = Boolean(r.enabled);
      cb.title = "Derin Kontrol bağlamına dahil et";
      cb.addEventListener("change", async () => {
        await apiFetch("/api/references/toggle", {
          method: "PATCH",
          body: JSON.stringify({ path: r.path, enabled: cb.checked }),
        });
      });

      const meta = document.createElement("div");
      meta.className = "source-meta";
      const name = document.createElement("div");
      name.className = "source-name";
      name.textContent = r.name;
      name.title = r.path;
      const sub = document.createElement("div");
      sub.className = "source-sub";
      const extLabel = (r.ext || "").replace(".", "").toUpperCase() || "DOSYA";
      const chars = Number(r.char_count || 0).toLocaleString("tr-TR");
      const chunks = Number(r.chunk_count || 0);
      const chunkSuffix = chunks > 0 ? ` · ${chunks} parça` : "";
      sub.textContent = r.exists ? `${extLabel} · ${chars} krk${chunkSuffix}` : "Dosya bulunamadı";
      meta.append(name, sub);
      left.append(cb, meta);

      const btns = document.createElement("div");
      btns.className = "source-btns";
      const delBtn = document.createElement("button");
      delBtn.className = "icon-btn danger";
      delBtn.textContent = "Sil";
      delBtn.addEventListener("click", async () => {
        await apiFetch("/api/references?path=" + encodeURIComponent(r.path), { method: "DELETE" });
        await loadState();
      });
      btns.appendChild(delBtn);

      row.append(left, btns);
      box.appendChild(row);
    });
  }

  async function addWorkingFile(path) {
    if (!path || !path.trim()) return;
    try {
      const res = await apiFetch("/api/working-files", {
        method: "POST",
        body: JSON.stringify({ path: path.trim(), set_active: true }),
      });
      $("working-path-input").value = "";
      showToast(
        `Eklendi: ${res.index.total_chapters} bölüm, ${res.index.total_paragraphs} paragraf (${res.index.elapsed_ms} ms)`,
        "ok"
      );
      await loadState();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function addReferenceFile(path) {
    if (!path || !path.trim()) return;
    try {
      const res = await apiFetch("/api/references", {
        method: "POST",
        body: JSON.stringify({ path: path.trim(), enabled: true }),
      });
      $("ref-path-input").value = "";
      showToast(
        `Kaynak eklendi (${Number(res.index.char_count || 0).toLocaleString("tr-TR")} temiz karakter).`,
        "ok"
      );
      await loadState();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function browseAndAdd(kind) {
    try {
      const res = await apiFetch("/api/browse-file", {
        method: "POST",
        body: JSON.stringify({ kind }),
      });
      if (!res.cancelled && res.path) {
        if (kind === "reference") await addReferenceFile(res.path);
        else await addWorkingFile(res.path);
      }
    } catch (err) {
      showToast("Dosya seçici açılamadı: " + err.message, "error");
    }
  }

  // --- Ayarlar & Modeller ---
  async function loadGeminiModels() {
    const sel = $("gemini-model-select");
    const status = $("gemini-key-status");
    const errEl = $("gemini-model-error");
    try {
      const info = await apiFetch("/api/models/gemini");
      const items =
        Array.isArray(info.model_items) && info.model_items.length
          ? info.model_items
          : (info.models || []).map((m) => ({ id: m, label: m }));

      if (status) {
        if (!info.api_key_configured) {
          status.textContent = "API anahtarı eksik: .env dosyasına GEMINI_API_KEY girin.";
        } else if (info.source === "google_ai_studio") {
          status.textContent = `Canlı Google AI Studio listesi (${items.length} model, güçlüden hafife).`;
        } else {
          status.textContent = `Canlı liste alınamadı; yedek liste gösteriliyor (${items.length} model).`;
        }
      }

      if (errEl) {
        if (info.error) {
          errEl.textContent = info.error;
          errEl.classList.remove("hidden");
        } else {
          errEl.textContent = "";
          errEl.classList.add("hidden");
        }
      }

      if (sel) {
        sel.innerHTML = "";
        items.forEach((item) => {
          const opt = document.createElement("option");
          opt.value = item.id;
          opt.textContent = item.label || item.id;
          sel.appendChild(opt);
        });
        const chosen = info.selected_model || appSettings.gemini_model;
        if (chosen && Array.from(sel.options).some((o) => o.value === chosen)) {
          sel.value = chosen;
        }
        if (info.source === "google_ai_studio" && chosen && chosen !== appSettings.gemini_model) {
          await saveSettingsPatch({ gemini_model: chosen });
        }
      }
    } catch (err) {
      if (status) status.textContent = "Modeller alınamadı.";
      if (errEl) {
        errEl.textContent = err.message || String(err);
        errEl.classList.remove("hidden");
      }
    }
  }

  async function saveSettingsPatch(patch) {
    const res = await apiFetch("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    appSettings = { ...appSettings, ...res.settings };
  }

  // --- Durum Yükleme & WebSocket ---
  async function loadState() {
    try {
      const st = await apiFetch("/api/state");
      appSettings = { ...appSettings, ...(st.settings || {}) };
      updateLlamaStatus(st.llama);
      updateIndexStatus(st.index_state);
      updateTokenUsage(st.today_usage);
      updateBudgetHint();
      renderWorkingFiles(st.working_files);
      renderReferences(st.reference_sources);

      if ($("toggle-ctrl-s")) $("toggle-ctrl-s").checked = Boolean(appSettings.auto_ctrl_s);
      if ($("toggle-idle")) $("toggle-idle").checked = Boolean(appSettings.auto_idle_8s);
      if ($("llama-url-input")) $("llama-url-input").value = appSettings.llama_url || "http://127.0.0.1:8080";
      if ($("idle-seconds-input")) $("idle-seconds-input").value = String(appSettings.idle_seconds || 8);
    } catch (err) {
      updateLlamaStatus({ online: false });
      showToast("Sunucuya bağlanılamadı: " + err.message, "error");
    }
  }

  function connectWebSocket() {
    if (ws) {
      try { ws.close(); } catch (_) {}
    }
    try {
      ws = new WebSocket(WS_URL);
      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(evt.data);
          if (msg.type === "status") {
            if (msg.llama) updateLlamaStatus(msg.llama);
            if (msg.index_state) updateIndexStatus(msg.index_state);
            if (msg.today_usage) updateTokenUsage(msg.today_usage);
          } else if (msg.type === "index_updated") {
            const meta = $("check-meta");
            if (meta) {
              meta.textContent = `Ctrl+S: ${msg.changed_paragraph_count} prg güncellendi (${msg.elapsed_ms} ms)`;
            }
            loadState();
          } else if (msg.type === "alerts") {
            if (msg.error) {
              showToast(msg.error, "error");
            } else if (msg.alerts && msg.alerts.length) {
              mergeAlerts(msg.alerts, false);
              showToast(`Ctrl+S kontrolü: ${msg.alerts.length} yeni öneri.`, "ok", 2800);
            }
          }
        } catch (_) {}
      };
      ws.onclose = () => {
        if (wsReconnectTimer) window.clearTimeout(wsReconnectTimer);
        wsReconnectTimer = window.setTimeout(connectWebSocket, 3500);
      };
    } catch (_) {
      wsReconnectTimer = window.setTimeout(connectWebSocket, 4000);
    }
  }

  function bindEvents() {
    $("toggle-ctrl-s")?.addEventListener("change", (e) => saveSettingsPatch({ auto_ctrl_s: e.target.checked }));
    $("toggle-idle")?.addEventListener("change", (e) => {
      saveSettingsPatch({ auto_idle_8s: e.target.checked });
      if (e.target.checked) resetIdleTimer();
    });

    $("btn-check-selection")?.addEventListener("click", () => runQuickCheck({ force: true, quiet: false }));
    $("btn-deep-check")?.addEventListener("click", runDeepCheck);
    $("btn-clear-alerts")?.addEventListener("click", () => {
      currentAlerts = [];
      renderAlerts();
    });

    $("btn-add-working-path")?.addEventListener("click", () => addWorkingFile($("working-path-input").value));
    $("btn-browse-working")?.addEventListener("click", () => browseAndAdd("working"));
    $("btn-add-ref-path")?.addEventListener("click", () => addReferenceFile($("ref-path-input").value));
    $("btn-browse-ref")?.addEventListener("click", () => browseAndAdd("reference"));

    $("btn-reindex-all")?.addEventListener("click", async () => {
      try {
        await apiFetch("/api/index/reindex", { method: "POST" });
        showToast("Tüm dosyalar yeniden indekslendi.", "ok");
        await loadState();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("btn-refresh-models")?.addEventListener("click", loadGeminiModels);
    $("gemini-model-select")?.addEventListener("change", (e) => saveSettingsPatch({ gemini_model: e.target.value }));

    $("btn-save-settings")?.addEventListener("click", async () => {
      try {
        await saveSettingsPatch({
          llama_url: $("llama-url-input").value.trim(),
          idle_seconds: Number($("idle-seconds-input").value || 8),
          gemini_model: $("gemini-model-select").value || appSettings.gemini_model,
        });
        showToast("Ayarlar kaydedildi.", "ok");
        await loadState();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("btn-reset-ignored")?.addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/alerts/ignored", { method: "DELETE" });
        showToast(`${res.cleared} yoksayılan kayıt sıfırlandı.`, "ok");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  async function bootstrap(info) {
    isOfficeHost = Boolean(info && info.host === Office.HostType.Word);
    initTabs();
    bindEvents();
    await loadState();
    await loadGeminiModels();
    connectWebSocket();
    if (isOfficeHost) {
      startCursorWatcher();
    }
    // Periyodik llama-server sağlık yoklaması
    window.setInterval(async () => {
      try {
        const h = await apiFetch("/api/health");
        updateLlamaStatus(h.llama);
        updateIndexStatus(h.index_state);
        updateTokenUsage(h.today_usage);
      } catch (_) {
        updateLlamaStatus({ online: false });
      }
    }, 10000);
  }

  if (typeof Office !== "undefined" && Office.onReady) {
    Office.onReady((info) => bootstrap(info));
  } else {
    document.addEventListener("DOMContentLoaded", () => bootstrap(null));
  }
})();
