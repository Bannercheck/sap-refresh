# sap-refresh

SAP sistem refresh'inin ABAP tarafındaki adımlarını yürüten komut satırı aracı. DB restore kapsam dışıdır; ayrı araçla yapılır ve tamamlandığı elle onaylanır.

Okuma yalnızca `hdbsql` ile (salt okunur), yazma yalnızca `R3trans` ile yapılır. Her `advance` ilk adımdan önce bağlı sistemin SID'ini envanterle karşılaştırır (uyuşmazsa hiçbir adım çalışmaz); yazan her adımdan önce (R3trans export/import) bu karşılaştırma yinelenir. Aynı çalıştırmada aynı anda yalnızca bir işlem (`advance`, `retry`, `skip`, `done`, `confirm-restore`) çalışabilir; diğeri "başka bir işlem bu çalıştırmada çalışıyor" hatasıyla durur. Parola saklanmaz: SSH anahtar dosyası ve `hdbuserstore` anahtarı kullanılır; maskelenen kolonlar diske `sha256:...` olarak yazılır.

## Kurulum

Sunucuya paketle kurulum (RHEL 8, kendi Python'uyla, systemd servisi, TLS, güncelleme ve geri dönüş): [KURULUM.md](KURULUM.md). Paket `scripts/build_package.sh` ile derlenir, uçtan uca sınaması `scripts/package_e2e.sh`. `main`'e her commit GitHub Actions ile test edilip paketlenir ve Releases'e konur: [OTOMATIK-PAKET.md](OTOMATIK-PAKET.md).

Geliştirme için Python 3.12 veya üstü gerekir.

```sh
pip install -e '.[dev]'
python -m pytest -q
```

Envanter: `inventory/ORNEK.yaml` dosyasını `inventory/<SID>.yaml` olarak kopyalayıp değerleri doldurun (host, instance no, şema, client, `<sid>adm` kullanıcısı, SSH anahtar dosyasının yolu, `hdbuserstore` anahtarının adı, çalışma dizini, komşu sistemler, yasak SID listesi). Depoya gerçek host ya da anahtar koymayın.

> **Uyarı — `work_dir`:** R3trans export dosyası (`.dat`) bu dizine yazılır ve restore boyunca RFC tablolarının **tek kopyasıdır**. `work_dir`, sunucu yeniden başlatıldığında ve DB restore sırasında silinmeyen kalıcı bir dizin olmalıdır (ör. `/usr/sap/<SID>/refresh`). `/tmp` ve `/var/tmp` altındaki dizinler envanter yüklenirken reddedilir.

Gerçek envanter dosyaları (`inventory/*.yaml`) `.gitignore` ile depo dışında tutulur; yalnızca `inventory/ORNEK.yaml` depodadır.

Adım kataloğu `steps/*.yaml` dosyalarındadır; dosyalar ad sırasıyla, adımlar dosya içindeki sırayla çalışır. `# Faz 0'da doğrulanacak` yorumlu tablolar pilot sistemde henüz doğrulanmamıştır.

### Katalog alanları: `enabled`, `capture`, `show`

- **`enabled`** (isteğe bağlı, `true`/`false`, varsayılan `true`): `enabled: false` olan adım katalogda doğrulanır ama çalıştırmaya girmez; `start`, `advance` ve `plan` onu içermez. `plan`, komut dökümünden sonra kapalı adımları `kapalı  <id>  <başlık>` satırlarıyla listeler. Açık bir `import` adımı, aynı `name` ile açık bir `export` adımı ister. Faz 0'da doğrulanacak yeni adımlar (`strustsso2_*`) kapalı gelir; `cors_parametre` (`icf/cors_enabled`) ve `cors_enabled_kontrol` açıktır, `sappfpar` çıktı biçimi pilotta doğrulanacak.
- **`capture`** adım türü: `params.command` komutunu çalıştırır, stdout'u satır satır kaydeder (`check` ile aynı yer tutucular: `{sid} {instance_no} {schema} {client} {hdb_key}`). Fazları `snapshot` gibidir (1–2 faz, sırada); ikinci fazda öncesiyle karşılaştırılır, `expect_no_diff: true` ise fark adımı `failed` yapar. Kayıtlar snapshot düzenindedir (`OUTPUT` tablosu, `LINE` kolonu); fark `diff RUN STEP` ile görülür. Komut başarısızsa mesaja yalnızca stderr girer.
- **`show`** (yalnızca `manual`, isteğe bağlı): elle yapılacak adımda gösterilecek `snapshot` ya da `capture` adımlarının id listesi, ör. `show: [httpurlloc]`.

## Komutlar

```
python -m app.cli [--inventory inventory] [--catalog steps] [--data data] <komut>
```

| Komut | Ne yapar |
|---|---|
| `plan --sid SID` | Çalıştırmadan tüm komutların dökümünü basar; sisteme bağlanmaz |
| `start --sid SID` | Yeni çalıştırma açar, numarasını basar |
| `advance RUN` | Sıradaki adımları çalıştırır; hata, elle yapılacak adım ya da Restore bekleniyor durumunda durur ve durumu basar |
| `status RUN` | Çalıştırma durumu ve her adım: `faz  durum  id  başlık  mesaj` |
| `confirm-restore RUN` | Restore tamamlandı onayı; Post process'e geçer |
| `done RUN STEP PHASE [--note METİN]` | Elle yapılan adımı tamamlandı işaretler |
| `retry RUN STEP PHASE` | Başarısız adımı yeniden denenecek yapar |
| `skip RUN STEP PHASE --reason METİN` | Adımı gerekçeyle atlar |
| `diff RUN STEP` | Snapshot adımının öncesi/sonrası farkını basar (değişen, eksik, yeni) |
| `serve [--host 127.0.0.1] [--port 8080] [--insecure-cookies] [--tls-cert PEM --tls-key PEM]` | Web arayüzünü başlatır (aşağıya bakın) |
| `version` | Sürümü basar (`VERSION` dosyası, yoksa pyproject sürümü + `-dev`) |
| `busy` | Çalışan adım varsa listeler; çıkış 0: boşta, 1: meşgul |
| `catalog list` | Birleşik kataloğu (sürüm + yerel katman) listeler: id, tür, fazlar, Açık/Kapalı, kaynak (Sürüm/Yerel); salt okunur |
| `backup HEDEF` | `state.db` ve `web.db`'nin tutarlı kopyasını boş `HEDEF` dizinine alır |
| `rfcsdk` | SAP NW RFC SDK durumu: Kurulu (sürüm) / Eksik / Bozuk, yol ve neden; çıkış 0: kurulu, 1: değil |

Dizinler bayrak > ortam değişkeni (`SAP_REFRESH_INVENTORY`, `SAP_REFRESH_STEPS`, `SAP_REFRESH_DATA`) > varsayılan sırasıyla belirlenir. Veritabanları `PRAGMA user_version` ile sürümlenir; daha yeni bir sürümle oluşturulmuş veritabanı açılmaz. Hata durumunda mesaj stderr'e yazılır, çıkış kodu 2'dir. Durum `data/state.db`'de, kayıtlar `data/runs/<RUN>/` altında tutulur.

## Web arayüzü

```sh
python -m app.cli user add ayse          # parola iki kez sorulur, en az 12 karakter
python -m app.cli serve --insecure-cookies   # yalnızca bu makineden: http://127.0.0.1:8080
```

- Girişsiz yalnızca `/login`, `/healthz` (`{"status":"ok","version":...}`) ve `/static/*` açıktır. Oturum çerezi (`sr_session`) `HttpOnly`, `SameSite=Strict` ve varsayılan olarak `Secure`'dur; `Secure` çerez düz HTTP üzerinden geri gönderilmez. Bu yüzden `serve` ağa açılacaksa (`127.0.0.1`/`localhost`/`::1` dışında) `--tls-cert` ve `--tls-key` zorunludur; `--insecure-cookies` yalnızca bu yerel adreslerle kabul edilir, aksi hâlde komut çıkış kodu 2 ile durur.
- 5 hatalı girişte hesap 15 dakika kilitlenir; hata mesajı kilit, kapalı hesap ve yanlış parolayı ayırt etmez. Başarılı giriş ve çıkış işlem kaydına yazılır. Boşta oturum 30 dakikada kapanır (ekrandaki otomatik yenileme süreyi uzatmaz).
- **Yönetim > Kullanıcılar** (`/admin/users`; rol yok, giriş yapabilen herkes yönetir): liste (durum Aktif / Kapalı / Kilitli, son giriş, "Parola değiştirmeli"), *Kullanıcı ekle* (geçici parola), kullanıcı sayfasında *Parola sıfırla* (oturumları kapanır), *Kapat* / *Aç* (kapalı kullanıcı giremez, oturumları kapanır; silme yok) ve *Kilidi aç*. Kimse kendini kapatamaz; son aktif kullanıcı kapatılamaz. Geçici parolayla giren kullanıcı parolasını değiştirmeden başka sayfa açamaz (sunucu tarafında; HTMX dahil). **Parolamı değiştir** (`/password`, üstteki kullanıcı adı): mevcut parola sorulur (yanlışı kilit sayacına işler); değişince diğer oturumlar kapanır, bu oturum yeni belirteçle sürer. Parola kuralı CLI ve web'de aynıdır (`app/users.py`): en az 12 karakter, kullanıcı adıyla aynı olamaz, eski/geçici parolayla aynı olamaz. Her işlem işlem kaydına yazılır (parola asla).
- **Yönetim > Güncelleme** (`/admin/update`): kurulu ve önceki sürüm, bekleyen istek, son sonuç (Başarılı / Geri dönüldü / Reddedildi + günlüğün son 40 satırı). *Paket yükle ve kur*: `.tar.gz`, sha256 özeti ve parolanız (yeniden; yanlışı kilit sayacına işler). Yükleme akışla `<data>/updates/` (700) altına yazılır (en çok 300 MB, akış sırasında), özet akışta hesaplanır; uyuşmazsa silinir. Dosya adı sunucuda üretilir (`<sha256>.tar.gz`, 600). Süren çalıştırma ya da bekleyen istek varsa reddedilir. Uyuşursa `request.json` bırakılır; root yetkili `sap-refresh-updater.path` → `sap-refresh-update --apply-request` isteği güvenilmez girdi olarak işler (bkz. KURULUM.md) ve sonucu `result.json`'a yazar; web bunu işlem kaydına bir kez işler ("Güncelleme istendi", "Güncelleme başarılı", "Güncelleme: geri dönüldü", "Güncelleme reddedildi"). Özellik **varsayılan kapalıdır** (`install.sh --web-update` ile açılır, `--no-web-update` ile kapanır; tercih güncellemede korunur); kapalıyken sayfa komut satırı komutunu gösterir. **Risk:** rol olmadığından giriş yapabilen her kullanıcı güncelleme yükleyebilir ve güncelleme root olarak kurulur. Parola denetimi yalnızca web tarafındadır; web süreci (`saprefresh` kullanıcısı) ele geçirilirse saldırgan parola bilmeden güncelleme isteği bırakıp root olabilir. Paket imzası doğrulanmaz.
- CLI kurtarma yolu: `user add` (ilk girişte değiştirme zorunlu değil), `user passwd`, `user list`, `user unlock <ad>`, `user enable <ad>`, `user disable <ad>`.
- Açılış sayfası **Dashboard** (`/`); üst menü: Dashboard, Çalıştırmalar (`/runs`), Sistemler, Katalog, Yönetim (Kullanıcılar, Güncelleme). Sayfalar: çalıştırmalar listesi, sistem başına komut dökümü (`/plan/<SID>`), çalıştırma sayfası (faz şeridi, faz başına adımlar, kapalı adımlar; açıkken 2 saniyede bir yenilenir), snapshot farkı, yazdırılabilir teslim raporu ve işlem kaydı.
- **Dashboard**: üstte sayı kartları (tamamlanan refresh / toplam çalıştırma, açık çalıştırma, otomatik işlem, elle onay, hata: şu an başarısız adım, tanımlı sistem), süren çalıştırma kartları (faz şeridi, ilerleme, sizi bekleyen adımlar), fazlara göre adım kartları (kaç kez çalıştı, başarılı / başarısız / atlanan dağılımı, son durum; ortalama süre yalnızca elle olmayan adımlarda, başarılı satırlardan) ve yan sütunda Araç durumu (sürüm, RFC SDK, katalog), Sistemler (SID başına son çalıştırma) ve Son işlemler (işlem kaydının son 8 satırı). Katalogda artık olmayan adımların geçmiş kayıtları sayılara girer, kart üretmez. Her adım kartında **Kapat** / **Aç** düğmesi vardır (Katalog ekranıyla aynı işlem ve kurallar: süren çalıştırma varken kilit, sürümde kapalı export/import açılamaz, import-export bağımlılığı, işlem kaydı); işlemden sonra aynı faz açık olarak Dashboard'a dönülür, sonuç ya da ret nedeni bantta gösterilir. Kilitliyken ya da açılamayan adımda düğme yerine kısa neden ve Katalog bağlantısı görünür. Kart üzerindeki Açık/Kapalı rozeti yalnızca durumdur. "Otomatik işlem" ve "Elle onay" ayrımı adımın bugünkü katalog türüne göredir (katalogda olmayan adım otomatik sayılır). Kopyalanan satır sayısı gösterilmez (veritabanında ayrı alan yok).
- **RFC SDK** (`app/rfcsdk.py`): `SAPNWRFC_HOME`, sonra `/usr/local/sap/nwrfcsdk` aranır; `lib/libsapnwrfc.so` ayrı, kısa ömürlü bir alt süreçte yüklenmeye çalışılır (5 sn zaman aşımı, web süreci kütüphaneyi yüklemez), sürüm `RfcGetVersion` ile okunur. Web arayüzünde sonuç 60 sn bellekte tutulur. Henüz SDK'yı kullanan adım yok; eksikliği hiçbir adımı engellemez.
- Dış kaynak yok: betik (`htmx.min.js` 2.x), stil ve ikonlar `app/web/static/` altından sunulur.

## Sistemler ve bağlantı kurulumu

- **Sistemler** ekranı (`/systems`) envanteri listeler, ekler (`/systems/new`) ve düzenler (`/systems/<SID>`). Kayıt `inventory/<SID>.yaml` dosyasına atomik olarak (geçici dosya + rename, izin 600) yazılır; CLI aynı dosyayı okur. Doğrulama `load_system` ile aynıdır (`check_system_data`). Var olan SID "ekle" ile ezilmez. Sistemin tamamlanmamış çalıştırması varken SID ve host değiştirilemez. Her ekleme/düzenleme işlem kaydına alan adlarıyla yazılır. `ssh_key` sorulmaz: `<data>/keys/<SID>_ed25519`.
- CLI: `python -m app.cli system list`, `python -m app.cli system add` (alanlar tek tek sorulur).
- Sistem sayfasındaki **Bağlantı kurulumu** (`app/connect.py`):
  1. *Parmak izini getir* → SHA256 gösterilir → *Onayla* ile `<data>/known_hosts`'a yazılır. Onaylanmamış host'a bağlanılmaz. `SSHRunner` bu dosyayı (varsa) `~/.ssh/known_hosts` ile birlikte kullanır.
  2. *SSH anahtarını kur*: anahtar yoksa ed25519 çifti üretilir (dizin 700, dosya 600); parola ile bağlanıp açık anahtar `~/.ssh/authorized_keys`'e bir kez eklenir, sonra anahtarla `true` çalıştırılarak sınanır.
  3. *HANA anahtarını kur*: `hdbuserstore SET <hdb_key> <host:port> <kullanıcı>`; parola pty üzerinden standart girdiye yazılır (komut satırına asla). Başarısızsa sunucuda elle çalıştırılacak parolasız komut gösterilir. **Gerçek sistemde doğrulanmadı.**
  4. *Bağlantıyı sına*: `sapcontrol ... GetProcessList` (çıkış kodu 3) ve `hdbsql -U <hdb_key> -x -a "SELECT 1 FROM DUMMY"`.
- Parolalar yalnızca o istekte kullanılır; log'a, işlem kaydına, yanıta ve diske yazılmaz. Her işlem 20 sn zaman aşımlıdır.

## Katalog ekranı

- **Katalog** ekranı (`/catalog`) adımları aşamalara göre (Ön hazırlık / Post process / Kontrol) listeler: başlık, id, tür, durum (Açık/Kapalı) ve kaynak (Sürüm/Yerel). Birden çok aşaması olan adım her aşamasında görünür; Aç/Kapat durumu tektir.
- Değişiklikler sürümle gelen `steps/` dosyalarına değil, veri dizinindeki yerel katmana yazılır: `<data>/katalog_yerel.yaml` (atomik, izin 600; güncellemede ezilmez). İçerik: `disabled` (kapatılan adımlar), `enabled` (sürümde kapalı gelip açılanlar; yalnızca `manual`, `snapshot`, `capture`, `check`), `steps` (elle eklenen adımlar). Dosya yoksa katalog sürümdekinin aynısıdır. Birleştirme tek yerdedir (`app/catalog_local.py`, `service.load_catalog_full`): CLI (`plan`, `start`, `advance`, `catalog list`) ve tüm web ekranları aynı birleşik kataloğu görür.
- **Kapat / Aç**: sürümde kapalı gelen `export`/`import` adımı arayüzden açılamaz (doğrulanmamış yazma adımı; düğme yerine neden yazar). Açık bir `import` adımı varken aynı `params.name`'li `export` adımı kapatılamaz, export kapalıyken import açılamaz. Bir `manual` adımın `show` listesindeki adım ya da `secstore_temizlik` kapatılırsa yalnızca uyarı verilir.
- **Elle adım ekle**: başlık (3–80 karakter), aşama, talimat (1–2000 karakter) ve "şu adımdan sonra" (o aşamadaki açık bir adım; boşsa aşamanın sonu). Tür her zaman `manual`, tek aşamalıdır; id başlıktan üretilir (`yerel_<başlık>`, benzersiz). Hedef adım sonradan kapatılır ya da kalkarsa yerel adım aşamanın sonuna düşer. Yerel adımlar düzenlenir ve (onay adımıyla) silinir; `show` desteklenmez.
- Yerel dosyada sürümde artık olmayan bir id hata değildir: yok sayılır ve ekranda "artık yok" notuyla listelenir (*Temizle*).
- **Kilit**: herhangi bir sistemde tamamlanmamış (Tamamlandı olmayan) çalıştırma varken katalog değiştirilemez; ekran salt okunur olur ve bu çalıştırmaları listeler, sunucu da değiştiren istekleri reddeder (409).
- Her değişiklik işlem kaydına kullanıcı, işlem ve adım id'siyle yazılır (talimat metni yazılmaz).

## Bir refresh'in akışı

1. `plan --sid C4Q` ile komut dökümünü gözden geçirin.
2. `start --sid C4Q` → çalıştırma numarası, ör. `1`.
3. **Ön hazırlık:** `advance 1`. Snapshot'lar alınır, RFC tabloları R3trans ile dışa alınır. Elle yapılacak adımda durur: talimatı uygulayın, `done 1 spnego pre`, tekrar `advance 1`. Bitince durum **Restore bekleniyor** olur.
4. DB restore'u ayrı araçla yapın, sonra `confirm-restore 1`.
5. **Post process:** `advance 1`. Sistem ayakta mı kontrol edilir, snapshot'lar yeniden okunup karşılaştırılır, SECSTORE temizliğinden sonra RFC tabloları geri yüklenir. Elle yapılacak adımları `done` ile onaylayın.
6. **Kontrol:** RFC tabloları öncesiyle karşılaştırılır; fark varsa adım `failed` olur: `diff 1 rfc_tablolari` ile inceleyin, düzeltip `retry 1 rfc_tablolari check` ve `advance 1`.
7. Durum **Tamamlandı** olduğunda `status 1` ile son durumu kaydedin.

Bir adım başarısız olursa akış durur; sebebi giderip `retry`, gerekirse gerekçeyle `skip` kullanın. `advance` kaldığı yerden devam eder; yarıda kesilen adım "yarıda kesildi" mesajıyla `failed` olur ve `retry` ile yeniden denenir.
