# Word Editor Companion

Türkçe roman ve oyun senaryosu yazımı için geliştirilmiş **Microsoft Word Eklentisi (Add-in)**, **FastAPI HTTPS arka ucu**, yerel **llama-server (GGUF)** entegrasyonu ve **Google AI Studio (Gemini)** destekli editör eşlikçisidir.

## Gereksinimler

- Windows 10/11 ve Microsoft Word (masaüstü)
- Python 3.10+
- İsteğe bağlı: Yerel LLM için `llama-server` ve uyumlu bir `.gguf` modeli
- Google AI Studio (Gemini) API anahtarı (derin kontrol özellikleri için)
- HTTPS geliştirme sertifikası için Node.js / `npx`

## Kurulum

1. **Sanal ortam oluşturup bağımlılıkları kurun:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. **Ortam değişkenlerini yapılandırın:**
   ```powershell
   Copy-Item .env.example .env
   ```
   `.env` dosyasını açıp `GEMINI_API_KEY` ve yerel LLM kullanıyorsanız `LLAMA_SERVER_PATH` / `GGUF_MODEL_PATH` alanlarını doldurun. Canlı `config.json` ilk çalıştırmada otomatik oluşturulur; şema örneği için [config.example.json](config.example.json) dosyasına bakabilirsiniz.

3. **Yerel HTTPS sertifikasını kurun:**
   ```powershell
   npx office-addin-dev-certs install
   ```

4. **Word eklentisini yan yükleyin (sideload):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup_word_sideload.ps1
   ```
   > SMB paylaşımı için betiğin çıktısında belirtilen `New-SmbShare` komutunu Yönetici PowerShell ile bir kez çalıştırmanız gerekebilir.

5. **Uygulamayı başlatın:**
   ```bat
   baslat.bat
   ```
   Ardından Microsoft Word içinden **Editör Eşlikçisi** sağ panelini açabilirsiniz.

## Git Hooks Kurulumu

Depo klonlandıktan sonra güvenlik ve kalite kontrollerini etkinleştirmek için şu komutu bir kez çalıştırın:

```powershell
git config core.hooksPath .githooks
```

### `.gitignore` ve `pre-commit` Neleri Korur?

- **`.gitignore`:** `.env` ve diğer gizli ortam dosyalarını, canlı `config.json` ve SQLite veritabanlarını (`*.db*`), büyük yerel model ve ikili dosyaları (`models/`, `llama_bin/`, `*.gguf`), SSL sertifika/anahtarlarını, `.venv` / `__pycache__` dizinlerini, Office geçici kilit dosyalarını ve yerel araç çalışma zamanı klasörlerini (`.github/modernize/`) depo dışında tutar.
- **`.githooks/pre-commit`:**
  1. Yasaklı/hassas veya çalışma zamanı dosyalarının stage edilmesini engeller.
  2. Varsayılan olarak 10 MB üzerindeki dosyaların commit edilmesini engeller (`SKIP_LARGE_FILE_CHECK=1` ile atlanabilir).
  3. Eklenen satırlarda olası API anahtarlarını ve özel anahtar bloklarını tarar (`.env.example`, `config.example.json` ve `.githooks/*` hariç).
  4. Çözülmemiş merge conflict işaretlerini (`<<<<<<<`, `=======`, `>>>>>>>`) engeller.
  5. Çalışan bir Python yorumlayıcısı varsa stage edilmiş `*.py` dosyalarında sözdizimi kontrolü yapar.
