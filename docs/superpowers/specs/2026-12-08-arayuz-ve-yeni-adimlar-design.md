# Plan 2: Web arayüzü + SPNEGO / STRUSTSSO2 / CORS adımları

## Context

Plan 1 bitti: motor, adım türleri ve komut satırı `/home/user/sap-refresh` altında `motor` dalında, 240 test geçiyor. Şimdi iki istek var:

1. Web arayüzü (LaMa benzeri izleme ve onay ekranı). Karar: ekip kullanacak, kullanıcı adı ve parola ile giriş.
2. SPNEGO, STRUSTSSO2 ve CORS bugün `manual` adım. İstek: refresh öncesi araç kendi üzerine alsın, sonrası geri yüklesin. CORS kararı: profil parametresi (RZ10/RZ11), yani dosya sisteminde durur ve refresh ezmez; yalnızca öncesi/sonrası karşılaştırılır.

Doğrulanmamış: SPNEGO ve STRUSTSSO2'nin hangi tablolarda durduğu ve PSE içeriğinin geri yükleme sonrası açılıp açılmadığı. CORS parametresinin tam adı da henüz bilinmiyor. Bunlar Faz 0'da (pilot sistemde) netleşir.

## Bölüm A – Katalog ve adım türü eklemeleri

Küçük, arayüzden bağımsız; önce yapılır.

| Ek | Ne yapar | Neden |
|---|---|---|
| `capture` adım türü | Bir komutun çıktısını öncesi/sonrası kaydeder, farkı çıkarır (`expect_no_diff` destekli). `snapshot` ile aynı dosya düzeni ve fark biçimi | CORS profil parametresi, `disp+work -v`, STMS dosyaları gibi tabloda durmayan değerler |
| Katalogda `enabled: false` | Adım yüklenir ama çalıştırmaya girmez; `plan` çıktısında "kapalı" olarak görünür | Tablo adı doğrulanmamış yazma adımlarını güvenle hazır bekletmek |
| `manual` adımda `show: [adım id]` | Onay ekranında o adımların ön hazırlık kaydını gösterir | Tasarımdaki "önceki değerleri gösterir" eksiğini kapatır |

Yeni katalog adımları:

| id | type | durum |
|---|---|---|
| `cors_parametre` | capture, phases `[pre, check]`, `expect_no_diff` | Parametre adı sizden gelince açılır; o zamana kadar `enabled: false` |
| `spnego_export` / `spnego_import` + `spnego` snapshot `[pre, check]` | export / import / snapshot | `enabled: false`; tablolar Faz 0'da doğrulanınca açılır |
| `strustsso2_export` / `strustsso2_import` + `strustsso2` snapshot `[pre, check]` | aynı | `enabled: false`; aday tablolar `SSF_PSE_H`, `SSF_PSE_D`, `TWPSSO2ACL`, `SNCSYSACL` (Faz 0'da doğrulanacak) |

Mevcut `spnego`, `strustsso2`, `uconcockpit` manual adımları, karşılıkları açılana kadar yerinde kalır; açıldığında manual adım katalogdan çıkarılır. Yeni kod yalnızca `capture` handler'ı ve katalog yükleyicideki iki alan; dışa al / geri yükle için mevcut `ExportHandler` / `ImportHandler` (`app/steps/r3trans.py`) aynen kullanılır.

## Bölüm B – Web arayüzü

### Teknoloji (benim seçimim)

FastAPI + Jinja2 şablonları + HTMX (depoya gömülü, CDN yok; iç ağda çalışır). Canlı durum için 2 saniyede bir HTMX yoklaması; SSE'den daha basit ve sağlam. Yeni bağımlılıklar: `fastapi`, `uvicorn`, `jinja2`, `python-multipart`.

### Yapı

```
app/service.py          CLI ve web'in ortak kullandığı yardımcılar (motor kurma, SID listesi, fark okuma)
app/web/main.py         uygulama, rotalar
app/web/auth.py         giriş, oturum, CSRF, kilitleme
app/web/webdb.py        users, sessions, audit tabloları (data/web.db)
app/web/worker.py       advance'i arka planda çalıştırma
app/web/templates/      base, login, runs, run, diff, report
app/web/static/         stil (Liquid Glass), htmx.min.js, SVG ikonlar
```

`app/cli.py` içindeki `_load_system`, `_status_lines`, `_diff_lines` mantığı `app/service.py`'ye taşınır; CLI oradan kullanır. Motor (`app/engine/engine.py`) ve depo (`app/engine/store.py`) değişmez; arayüz `Engine.start/advance/confirm_restore/confirm_manual/retry/skip/plan` metotlarını çağırır.

### Ekranlar

| Ekran | İçerik |
|---|---|
| Giriş | Kullanıcı adı, parola |
| Çalıştırmalar | Liste (SID, durum, tarih, başlatan); "Yeni çalıştırma" (envanterdeki SID'lerden seçilir); seçilen SID için komut dökümü (`plan`) |
| Çalıştırma | Faz şeridi: Ön hazırlık → Restore bekleniyor → Post process → Kontrol → Tamamlandı. Faz başına adım listesi: durum, mesaj, süre. Düğmeler: İlerle, Tekrar dene, Atla (gerekçe zorunlu), Tamamlandı (not). Hata bandı (ör. SID uyuşmazlığı, "başka bir işlem çalışıyor") |
| Restore onayı | "Restore tamamlandı" düğmesi SID'in elle yazılmasını ister; import'un önündeki son kapı |
| Fark | Adım başına tablo: değişen (eski → yeni), eksik, yeni satırlar; maskeli değerler özet olarak |
| Teslim raporu | Yazdırılabilir sayfa: özet, tüm adımlar, kim neyi ne zaman onayladı/atladı, farklar |
| İşlem kaydı | Çalıştırma başına kim, ne zaman, hangi işlemi yaptı |

### Güvenlik

- Parolalar `hashlib.scrypt` ile özetlenir (ek bağımlılık yok). Kullanıcı ekleme yalnızca komut satırından: `python -m app.cli user add <ad>`; parola `getpass` ile sorulur, argüman ya da log olarak geçmez.
- Sunucu taraflı oturum (rastgele belirteç, `HttpOnly`, `SameSite=Strict`, `Secure`), 8 saat hareketsizlikte düşer. Her POST'ta CSRF belirteci.
- 5 hatalı girişte kullanıcı 15 dakika kilitlenir.
- Varsayılan dinleme adresi `127.0.0.1`. Ağdan erişim için önüne TLS'li ters proxy konur (README'de anlatılır); parola düz HTTP'den geçmez.
- Her durum değiştiren işlem (başlat, ilerle, restore onayı, tamamlandı, tekrar dene, atla) kullanıcı adıyla işlem kaydına yazılır.
- İlk sürümde tek rol var: giriş yapan herkes her işlemi yapabilir. Rol ayrımı gerekirse sonra eklenir.

### Arka plan çalıştırma

"İlerle" isteği hemen döner; `advance` arka plan iş parçacığında çalışır. Eşzamanlılığı motorun mevcut çalıştırma kilidi korur. İş parçacığındaki hata (ör. `EngineError`) işlem kaydına yazılır ve sayfada bant olarak görünür. Sunucu yeniden başlarsa yarıda kalan adım, motorun mevcut kuralıyla "yarıda kesildi" olur.

### Tasarım

Liquid Glass: yarı saydam, bulanık arka planlı paneller; `backdrop-filter` desteklenmiyorsa ya da kullanıcı saydamlığı azaltmışsa düz renkli yedek. Açık ve koyu tema. ui-ux-pro-max kuralları: WCAG AA kontrast (cam üstü metinler dahil), 44 px dokunma alanı, yatay kaydırma yok (dar ekranda tablolar kart düzenine geçer), emoji ikon yok (satır içi SVG), klavye ile tam kullanım, görünür odak.

## Görev sırası

- [ ] 0. `motor` dalını `main`'e birleştir (yerel; uzak depo yok), `arayuz` dalını aç.
- [ ] A1. Katalogda `enabled` alanı + `plan` çıktısında gösterimi.
- [ ] A2. `capture` adım türü.
- [ ] A3. `manual` adımda `show` alanı (katalog doğrulaması) + yeni katalog adımları.
- [ ] B1. `app/service.py` (CLI'dan ortak mantığın taşınması).
- [ ] B2. `webdb` + giriş/oturum/CSRF/kilitleme + `user add` komutu.
- [ ] B3. Çalıştırmalar ve çalıştırma ekranı (salt görüntüleme + yoklama).
- [ ] B4. İşlemler (başlat, ilerle arka planda, restore onayı, tamamlandı, tekrar dene, atla) + işlem kaydı.
- [ ] B5. Fark ekranı + manual adımda önceki değerler.
- [ ] B6. Teslim raporu.
- [ ] B7. Liquid Glass stil, erişilebilirlik ve görsel doğrulama.

Onaydan sonra süreç Plan 1 ile aynı: tasarım dokümanına ek, writing-plans ile ayrıntılı uygulama planı, kod Opus ajanlarıyla test önce yazılır, her görev incelenir, sonda tüm dal incelemesi.

## Pilot sistem (kullanıcıdan)

- SID `C4S`, işletim sistemi kullanıcısı `c4sadm`. Envanter dosyası `inventory/C4S.yaml` (depoya girmez, `.gitignore`'da); komşu sistemler C4Q, C4R, B4Q.
- DB kullanıcısı: `SYSTEM` kullanılmaz. Ayrı bir `REFRESHER` kullanıcısı açılır; yetkisi yalnızca SAP şemasında `SELECT`. Araç DB'ye yazmadığı için başka yetki gerekmez.
- Parola sohbete ya da depoya yazılmaz: `c4sadm` altında `hdbuserstore SET REFRESHER <host>:<port> REFRESHER` komutunu siz çalıştırırsınız, parolayı komut sorar. Araç yalnızca anahtar adını (`REFRESHER`) bilir.
- Restore hedefteki DB kullanıcılarını da ezer. `REFRESHER` kaynak sistemde de aynı parolayla bulunmalı ya da restore sonrası yeniden oluşturulmalı; yoksa Post process'teki okuma adımları bağlanamaz.

## Sizden gerekenler

- CORS profil parametresinin tam adı (RZ11'de göründüğü gibi).
- C4S'in host adı ve HANA SQL portu, SAP şema adı, client numarası, `work_dir` için kalıcı bir dizin.
- Aracın çalışacağı Linux sunucu ve oradan `c4sadm@<host>` için SSH anahtarı.
- `REFRESHER` kullanıcısının açılması (HANA ekibi) ve yukarıdaki `hdbuserstore` kaydı.
- Bunlar tamamlanınca Faz 0 keşfi yapılır; SPNEGO ve STRUSTSSO2 adımları bu keşiften sonra açılır. Arayüz geliştirmesi bunları beklemez.

## Doğrulama

- `python3 -m pytest -q`: mevcut 240 test + yeni testler. Web testleri FastAPI `TestClient` ve `FakeRunner` ile:
  - girişsiz istek giriş sayfasına yönlenir; yanlış parola reddedilir; 5 hatadan sonra kilit; CSRF belirteci olmayan POST reddedilir;
  - HTTP üzerinden uçtan uca akış: başlat → ilerle → manual onaylar → restore onayı (yanlış SID yazılırsa reddedilir) → Tamamlandı;
  - her işlem, doğru kullanıcı adıyla işlem kaydında;
  - `DBCON` parolası hiçbir sayfada ham görünmez;
  - `enabled: false` adım çalıştırmaya girmez; `capture` öncesi/sonrası farkı çıkarır.
- Elle: `uvicorn` ile yerelde başlatıp Playwright ile giriş → çalıştırma → fark → rapor akışının ekran görüntüleri (masaüstü ve telefon genişliği, açık ve koyu tema).
- Erişilebilirlik: kontrast ölçümü (AA), 44 px hedef ve yatay kaydırma denetimi Playwright betiğiyle; sonuçlar ekran görüntüsüyle birlikte sunulur.
