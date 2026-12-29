---
name: no-hardcoding
description: >-
  Use this skill whenever designing fixes, editing LLM prompts, writing parsers
  or validators, or auditing code and tests to prevent hardcoded shortcuts,
  user-example overfitting, phrase blacklists, domain-specific field names, or
  test-fitting.
---

# Sıfır Hardcoding ve Genellenebilir Çözüm Prosedürü

Bu beceri, projede hiçbir zaman kullanıcı örneklerine, tekil vakalara veya test verilerine göre özel kural/istisna gömülmemesini güvence altına alır.

## Uygulama Adımları

1. **Kök Neden ve Mimari Kontrol:**
   - Bir hata veya false-positive bildirildiğinde "hangi kelimeyi/cümleyi engellerim?" yerine "hangi yapısal, şema veya mantık eksikliği bu sınıftaki tüm hatalara yol açıyor?" sorusunu yanıtla.
   - Çözümü genel kural, yapılandırılmış çıktı şeması, örnekleme ayarı veya evrensel değişmez (invariant) olarak tasarla.

2. **Kullanıcı Örneği ve Kara Liste Kontrolü:**
   - Kullanıcının sohbet içinde verdiği örnek cümleleri, kelimeleri, özel adları veya model gerekçe metinlerini prompta, regex'e, `if` koşuluna veya kara listeye (blacklist) ekleme.
   - Few-shot gerekiyorsa yalnızca kullanıcı açıkça isterse ve problem alanıyla/örneklerle örtüşmeyen tamamen nötr örnekler kullan; varsayılan olarak 0-shot genel kural + katı şema tercih et.

3. **Şema ve Veri Bağımsızlığı Kontrolü:**
   - Ayrıştırıcı, indeksleyici ve filtrelerde tek bir belgeye ait JSON anahtarları, değişken adları veya sabit başlık/dosya isimleri kullanma.
   - Genel veri tipi, yapı ve biçim kuralları (ör. skaler alan çıkarma, genel teknik/asset anahtarlarını atlama) uygula.

4. **Bağımsız Doğrulama Kontrolü:**
   - Testlerde promptta veya kodda geçen hiçbir örneği kullanma.
   - Daha önce görülmemiş gerçek veriler ve yeni hata enjeksiyonlarıyla hem sessizlik hem yakalama başarısını ham model çıktısı üzerinden ölç.

5. **Bitiriş Öncesi Tarama (Audit):**
   - Değişiklik yapılan dosyalarda kullanıcı örnekleri, belgeye özel anahtarlar/değişken adları veya ifade kara listesi kalıp kalmadığını metin aramasıyla doğrula.
   - Sonuçta bir tekil vakaya dayanarak eklenmiş hiçbir istisna yoksa görevi tamamla; varsa genel çözüme dönüştür ve testi yeniden çalıştır.
