# SAP Refresh Otomasyon Aracı (LaMa benzeri, yalnızca ABAP tarafı)

## Context

Sistem refresh'inde ön hazırlık, post process ve kontrol adımları bugün elle yapılıyor: ekran görüntüsü alınıyor, refresh sonrası gözle karşılaştırılıp değerler geri yazılıyor. Amaç bu işi LaMa benzeri kendi web uygulamamızla otomatize etmek.

Kullanıcının verdiği kararlar:
- DB restore kapsam dışı; ayrı bir araçla yapılıyor. Araç yalnızca ABAP tarafını yürütür.
- Biçim: kendi web uygulaması.
- Erişim: `<sid>adm` ile SSH + HANA'da salt okunur DB kullanıcısı.
- İlk sürüm: tek sistemle pilot.
- Ekran görüntüleri yalnızca geri yazarken karşılaştırmak için; yerine veri kaydı + otomatik fark kullanılacak.

Doğrulanmamış varsayımlar (Faz 0'da pilot sistemde salt okunur kontrol edilecek): tablo adları (`LDAPSERVER`, `LDAPGATEW`, `RZLLITAB`, `USER_DIR`, `RSBASIDOC`, `RSLOGSYSDEST`, `TMSCSYS`, `TMSCDOM`, SPNEGO ve SAML2 tabloları), `R3trans` ile tablo düzeyinde export/import'un 12 RFC tablosunda çalışması.

## Yaklaşım

Otomasyonun beyni SAP'nin dışında durur, çünkü hedef sistemin içindeki her şey refresh ile silinir. Araç SSH ile bağlanır; okuma `hdbsql` (salt okunur), yazma yalnızca `R3trans`/`tp` ile yapılır. DB'ye dışarıdan doğrudan yazılmaz.

### Bileşenler

| Bileşen | İçerik |
|---|---|
| Envanter | `inventory/<SID>.yaml`: SID, host, instance no, şema, client, komşu sistemler (C4Q, C4R, C4S, B4Q), üretim SID yasak listesi |
| Adım kataloğu | `steps/*.yaml`: her adımın türü, fazı, tabloları, anahtar ve maskelenecek kolonları |
| Motor | Çalıştırma durum makinesi: `ÖN HAZIRLIK → RESTORE BEKLENİYOR → POST PROCESS → KONTROL → RAPOR`. Adım durumu SQLite'ta; hata olursa durur, kaldığı adımdan devam eder, adım tek başına yeniden denenebilir |
| Çalıştırıcı | SSH üzerinden komut çalıştırma; testlerde sahte çalıştırıcı. `dry-run` modu komutu çalıştırmadan gösterir |
| Arayüz | Çalıştırma listesi, canlı adım durumu, öncesi/sonrası fark ekranı, onay düğmeleri, teslim raporu. Liquid Glass tasarım, ui-ux-pro-max kuralları |

### Adım türleri

| Tür | Ne yapar | Listedeki adımlar |
|---|---|---|
| `snapshot` | Tabloyu `hdbsql` ile okur, `runs/<id>/pre` ve `post` altına yazar, farkı çıkarır | Versiyonlar, LDAP, ZBCT_SYSTEMS, HTTPURLLOC, SPNEGO, STMS, RSA1 source system, RZ12, AL11, DBCON, STRUSTSSO2 sertifika listesi |
| `export` / `import` | `R3trans` ile dışa alır, restore sonrası geri yükler | 12 RFC tablosu (RFCDES … RFCTYPE). Çalışmazsa yedek yol: bugünkü TOC yöntemi + `tp import` |
| `manual` | Akışı durdurur, yapılacak işi ve önceki değerleri gösterir, "tamamlandı" onayı bekler | SAML2 export/import ve metadata, UCONCOCKPIT, PAPM, SECSTORE temizliği, SDA bağlantısı, komşu sistem RFC testleri |
| `check` | Beklenen değeri doğrular | Sistem ayakta mı (`sapcontrol`), SID doğru mu, CORS parametresi, import sonrası RFC tabloları öncesiyle aynı mı |

`manual` adımlar ilk sürümde bilinçli olarak yarı otomatik; pilot sonrası tek tek otomatiğe alınır (v2).

### Güvenlik kuralları

- Her yazma adımından önce SID koruması: bağlanılan sistemin SID'i envanterdeki hedefle aynı değilse ya da üretim yasak listesindeyse adım çalışmaz.
- Parola saklanmaz: SSH anahtarı ve `hdbuserstore` anahtarı kullanılır; depoya sır girmez.
- Kayıtlarda parola/hash kolonları maskelenir.
- Restore tamamlandı bilgisi kullanıcı onayıyla gelir (ileride restore aracından webhook eklenebilir).

### Teknoloji (benim seçimim)

Python 3.12, FastAPI, SQLite, asyncssh, sunucu tarafı şablon + HTMX + SSE, pytest. Konum: `/home/user/sap-refresh/` (yeni git deposu).

```
sap-refresh/
  app/engine/      durum makinesi, adım arayüzü, çalıştırıcı
  app/steps/       snapshot, export_import, manual, check
  app/web/         rotalar, şablonlar, stil
  inventory/       <SID>.yaml
  steps/           adım katalog dosyaları
  tests/
  docs/superpowers/specs/  tasarım dokümanı
```

## Fazlar

- [ ] **Faz 0 – Keşif (salt okunur):** Pilot sistemde erişimi, tablo adlarını, `hdbsql` ve `R3trans` export'unu doğrula; sonuçları tasarım dokümanına yaz.
- [ ] **Faz 1 – Motor:** Envanter, adım arayüzü, durum makinesi, kaldığı yerden devam, sahte çalıştırıcı, `dry-run`. Komut satırından çalışır.
- [ ] **Faz 2 – Snapshot ve fark:** A grubu adımları, maskeleme, fark çıktısı.
- [ ] **Faz 3 – RFC export/import:** SID koruması ile birlikte.
- [ ] **Faz 4 – Arayüz:** Çalıştırma ekranı, fark ekranı, onaylar.
- [ ] **Faz 5 – Manual adımlar ve teslim raporu.**
- [ ] **Faz 6 – Pilot:** Gerçek bir refresh'te elle yönteme paralel çalıştır, sonuçları karşılaştır; v2 listesini çıkar.

Uygulama sırası: onaydan sonra tasarım dokümanı yazılır, ardından writing-plans ile faz bazında ayrıntılı uygulama planı çıkarılır. Kod Opus ajanlarına verilir, her adım test-driven-development ile yazılır.

## Ön koşullar (sizden)

1. Pilot sistemin SID'i ve hostu; aracın çalışacağı Linux sunucu (SAP hostlarına SSH erişimli).
2. `<sid>adm` için SSH anahtarı.
3. Salt okunur DB kullanıcısı. Dikkat: restore hedefteki DB kullanıcılarını da ezer; kullanıcı kaynak sistemde de aynı şekilde bulunmalı ya da restore aracı sonrasında yeniden oluşturmalı.
4. UCONCOCKPIT'te yaptığınız ayar ve PAPM'de baktığınız kontrolün tarifi.

## Açık noktalar

- BDLS, batch job'ların durdurulması, SCOT ve SCC4 listede yok; kapsam dışı sayıldı. Eklenecekse `manual` ya da yeni adım olarak girer.
- SAML2 ve SECSTORE'un tam otomasyonu Faz 0 keşfine bağlı.

## Doğrulama

- Birim testleri: `pytest` sahte çalıştırıcıyla; durum makinesi, kaldığı yerden devam, fark, maskeleme, SID koruması (yanlış SID'de yazma adımının reddedildiği test).
- `dry-run`: pilot envanteriyle tüm akışın üreteceği komutların dökümü; gözden geçirilir.
- Pilot: ön hazırlık kaydı, aynı anda elle alınan ekran görüntüleriyle karşılaştırılır; refresh sonrası fark ekranı ve RFC import sonucu elle kontrol edilen sonuçla eşleşmeli.
- Arayüz: Playwright ekran görüntüsü; WCAG AA kontrast, 44 px dokunma alanı, yatay kaydırma yok.
