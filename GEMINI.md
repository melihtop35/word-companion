# Word Editor Companion — Proje Kuralları

## Sıfır Hardcoding ve Genellenebilirlik İlkesi

Bu projede çalışan tüm geliştirme, hata düzeltme ve iyileştirme görevlerinde aşağıdaki kurallar **her zaman** geçerlidir:

1. **Sıfır Hardcoding Kuralı:** Kullanıcının sohbet sırasında örnek, hata bildirimi veya açıklama olarak verdiği cümleleri, kelimeleri, karakter/dosya adlarını veya modelin ürettiği hata gerekçelerini koda, prompta, regex'e ya da kara listeye (blacklist) kesinlikle gömme.
2. **Test Hilesi Yasağı:** Tekil bir vakayı susturmak veya bir testin geçmesini sağlamak için özel `if`/istisna, kelime filtresi, gerekçe kalıbı veya örnek aynalaması yazma. Her çözüm genel kural, yapılandırılmış şema, örnekleme parametresi veya mimari düzeyde olmalıdır.
3. **Şema ve Veri Bağımsızlığı:** Parser, indeksleyici ve doğrulayıcılarda tek bir belgeye veya dosya türüne özel alan/değişken adları yerine veriden bağımsız genel algoritmalar kullan.
4. **Bağımsız Doğrulama:** Kalite testlerinde promptta veya kodda geçen hiçbir örneği kullanma; tamamen görünmemiş gerçek veriler ve yeni hata türleriyle genellemeyi ölç.
5. **Canlı Dosya Güvenliği:** Kullanıcının gerçek belgelerini, canlı `editor_companion.db` ve `config.json` dosyalarını test sırasında asla değiştirme; testleri yalnızca izole kopyalar üzerinde yürüt ve bitince temizle.
