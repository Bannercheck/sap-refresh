# Kurulum (RHEL 8, x86_64)

Paket kendi Python'unu (CPython 3.12, glibc ≥ 2.17) ve bağımlılıklarını içerir; sistem Python'u
ve internet gerekmez. Gerekenler: `openssl` (sertifika için), `systemd`, `runuser`, `flock`.

## Kurulum

```sh
sha256sum -c sap-refresh-<sürüm>-linux-x86_64.tar.gz.sha256
tar xzf sap-refresh-<sürüm>-linux-x86_64.tar.gz
cd sap-refresh-<sürüm>
sudo ./install.sh
```

`sha256sum -c` yalnızca **bütünlük** sağlar (indirme ya da kopyalama sırasında bozulmadı): özet
dosyası paketle aynı yerden geliyorsa, paketi değiştiren biri özeti de değiştirebilir. Özeti
paketten **ayrı bir kanaldan** (ör. sürüm notu, yetkili kişiden doğrudan) alıp karşılaştırın.

Kurulanlar:

| Yol | İçerik |
|---|---|
| `/opt/sap-refresh/releases/<sürüm>/`, `current` | kod, Python, adım kataloğu (`steps/`) |
| `/var/lib/sap-refresh/` (700, `saprefresh`) | `data/` (veritabanları), `inventory/`, `tls/`, `backups/` |
| `/usr/local/bin/sap-refresh` | komut sarmalayıcısı (root ile çağrılınca `saprefresh` olarak çalışır) |
| `/usr/local/bin/sap-refresh-update` | güncelleme ve geri dönüş |
| `/etc/sap-refresh/sap-refresh.conf` | kurulum yolları |
| `/etc/systemd/system/sap-refresh.service` | servis: `https://<makine>:8443/` |

Yollar ve port ortam değişkenleriyle değişir: `SAP_REFRESH_PREFIX`, `SAP_REFRESH_STATE_DIR`,
`SAP_REFRESH_USER`, `SAP_REFRESH_BIN_DIR`, `SAP_REFRESH_PORT` (ör. `sudo SAP_REFRESH_PORT=9443 ./install.sh`).
`install.sh` yeniden çalıştırılabilir; veri dizinine ve var olan sertifikaya dokunmaz. Yollarda
`$`, ters tırnak, tırnak, boşluk ve yeni satır olamaz; kod ve veri dizini için `/`, `/usr`,
`/var`, `/opt`, `/etc`, `/home`, `/root` ve tek bileşenli yollar kabul edilmez. Kurulum kod ve veri
dizinine işaret dosyası yazar (`.sap-refresh-install`, `.sap-refresh-state`); boş olmayan,
işaretsiz bir dizine kurmaz, `uninstall.sh` da işaretsiz dizini silmez.
`--no-user` ile kurulumda servis root olarak çalışır (kurulum uyarır); üretimde kullanmayın.

Envanter: `/var/lib/sap-refresh/inventory/ORNEK.yaml` dosyasını `<SID>.yaml` olarak kopyalayıp
doldurun (`sudo -u saprefresh cp ...`). Komutlar: `sudo sap-refresh plan --sid C4Q` vb.

## SAP NW RFC SDK

SDK pakete dahil değildir; SAP'den indirip açın. Varsayılan yer `/usr/local/sap/nwrfcsdk`
(`lib/libsapnwrfc.so` bu dizinin altında olmalı):

```sh
sudo mkdir -p /usr/local/sap
sudo cp -r nwrfcsdk /usr/local/sap/          # açılmış SDK klasörü
sudo chmod a+rX /usr/local/sap && sudo chmod -R a+rX /usr/local/sap/nwrfcsdk
sudo restorecon -R /usr/local/sap            # SELinux açıksa
echo /usr/local/sap/nwrfcsdk/lib | sudo tee /etc/ld.so.conf.d/nwrfcsdk.conf && sudo ldconfig
sudo sap-refresh rfcsdk                      # doğrulama: Kurulu ve sürüm
```

`chmod` şarttır: servis kullanıcısı (`saprefresh`) üst klasöre (`/usr/local/sap`) giremezse
durum **Bozuk** olur, neden olarak "SDK klasörüne erişilemiyor (izin)" ve düzeltme komutu
yazılır; kurulum da aynı uyarıyı verir. `ldconfig` sap-refresh için gerekmez (kütüphaneyi
yüklerken alt sürece `LD_LIBRARY_PATH=<yol>/lib` verir); SDK'nın kendi komutlarının (`startrfc`
vb.) kütüphaneyi bulması içindir. Başka bir yere açtıysanız:

```sh
sudo ./install.sh --rfcsdk /opt/sap/nwrfcsdk
```

İstenen yol `sap-refresh.conf`'a (`SAP_REFRESH_RFCSDK`) her durumda yazılır; sonraki kurulum ve
güncelleme aynı yola bakar. Kütüphane bulunursa birime `Environment=SAPNWRFC_HOME=<yol>` yazılır;
bulunamazsa kurulum uyarı verip sürer (çıkış 0). SDK'yı sonradan açınca `sudo ./install.sh`'ı
yeniden çalıştırın: birim değiştiyse ve çalışan adım yoksa servis yeniden başlatılır; çalışan adım
varsa başlatılmaz, adım bitince `sudo systemctl restart sap-refresh` ile siz başlatırsınız.
Yollarda `%` kabul edilmez (systemd özel ifadesi).
Durum: `sudo sap-refresh rfcsdk` (Kurulu ve sürüm / Eksik / Bozuk ve neden) ya da Dashboard'daki
Araç durumu kartı. Şu an SDK'yı kullanan adım yok.

## İlk kullanıcı

Kurulum sonunda kullanıcı yoksa sorulur. Sonradan:

```sh
sudo sap-refresh user add ayse      # parola iki kez sorulur, en az 12 karakter
```

Diğer kullanıcılar arayüzden eklenebilir (Yönetim > Kullanıcılar). Arayüze girilemiyorsa
komut satırı kurtarma yoludur: `sudo sap-refresh user passwd <ad>`, `user unlock <ad>`,
`user enable <ad>`, `user disable <ad>`, `user list`.

## Sertifika

İlk kurulumda kendinden imzalı sertifika üretilir (CN ve SAN: makine adı, SAN: 127.0.0.1;
825 gün). Kurum sertifikasıyla değiştirmek için:

```sh
sudo install -o saprefresh -g saprefresh -m 644 sunucu.pem  /var/lib/sap-refresh/tls/cert.pem
sudo install -o saprefresh -g saprefresh -m 600 sunucu.key  /var/lib/sap-refresh/tls/key.pem
sudo systemctl restart sap-refresh
```

`cert.pem` ara sertifikaları da (sunucu sertifikasından sonra) içerebilir.

## Güvenlik duvarı ve SELinux

- firewalld açıksa kurulum, portu açan komutu yalnızca yazdırır:
  `firewall-cmd --permanent --add-port=8443/tcp && firewall-cmd --reload`.
- SELinux (enforcing): servis `unconfined_service_t` alanında çalışır; ek kural gerekmez. Kod
  kopyalanırken etiket kaynaktan taşınmaz, `restorecon` uygulanır. Sorun olursa:
  `sudo restorecon -Rv /opt/sap-refresh /usr/local/bin/sap-refresh*` ve
  `sudo ausearch -m avc -ts recent`.

## Güncelleme

```sh
sudo sap-refresh-update sap-refresh-<yeni>-linux-x86_64.tar.gz
```

`.sha256` dosyası paketin yanında olmalı (ya da `--sha256 <özet>`; doğrulamasız: `--force`).
Özet yalnızca bütünlüğü doğrular; özeti ayrı bir kanaldan doğrulayın (bkz. Kurulum).

Sıra: paket doğrulanır (özet, yapı, sürüm adı; kurulu, önceki ya da `releases/` altında var olan
bir sürüm adı reddedilir) → süren bir çalıştırma (çalışan adım) varsa servise hiç
dokunulmadan çıkılır (yarıda kesilmiş, bayat bir adım varsa arayüzde çalıştırmayı İlerle ile
sürdürün) → servis durur ve süren çalıştırma bir kez daha denetlenir (o arada başlamışsa servis
yeniden başlatılır, güncelleme yapılmaz) → veritabanları
`/var/lib/sap-refresh/backups/<zaman>-<eski sürüm>/` altına yedeklenir → yeni sürüm kurulur;
sarmalayıcı (`sap-refresh`), `sap-refresh-update` ve systemd birimi yeni paketten yazılır
(`daemon-reload`) → servis yeni sürümle başlar. `/healthz` 30 saniye içinde yeni sürümü
göstermezse, ya da güncelleme bu aşamada hata verir veya kesilirse (Ctrl-C, INT/TERM/HUP), eski
sürüm, eski sarmalayıcı/güncelleyici/birim ve yedek otomatik geri gelir ve servis başlatılır.
Son 3 sürüm ve son 5 yedek saklanır. Durum: `sudo sap-refresh-update --status`.

Yedek yalnızca `state.db` ve `web.db`'yi kapsar. Envanter (`inventory/`), SSH anahtarları
(`data/keys/`) ve onaylı parmak izleri (`data/known_hosts`) sürümden bağımsız veri dizininde
(`/var/lib/sap-refresh/`) durur, güncellemede değişmez ve yedeğe girmez; bunları ayrıca yedekleyin.
Katalog ekranında yapılan yerel katalog değişiklikleri (kapatılan/açılan adımlar, elle eklenen
adımlar) de veri dizinindedir (`/var/lib/sap-refresh/data/katalog_yerel.yaml`); güncellemede korunur,
yedeğe girmez. Yeni sürümde kalkan bir adıma ait yerel kayıt Katalog ekranında "artık yok" olarak
görünür.

`sap-refresh.conf` yalnızca sahibi root ise ve grup/diğerleri yazamıyorsa okunur. Kod ve veri
dizinleri aynı ya da iç içe olamaz.

`/healthz` sürümü yalnızca aynı makineden (loopback) gelen isteklere gösterir; `X-Forwarded-For`
dikkate alınmaz. Aynı makinede bir ters vekil (reverse proxy) kullanılırsa vekilin istekleri
loopback'ten geldiği için `/healthz` sürümü dış isteklere de görünür.

### Arayüzden güncelleme (varsayılan kapalı)

Kurulumda **kapalı** gelir; Güncelleme sayfası komut satırı komutunu gösterir. Açmak (yalnızca
systemd'li kurulumda) ve kapatmak için:

```sh
sudo /opt/sap-refresh/current/install.sh --web-update      # aç
sudo /opt/sap-refresh/current/install.sh --no-web-update   # kapat
```

Tercih `sap-refresh.conf`'ta (`SAP_REFRESH_WEB_UPDATE`) kalıcıdır; `sap-refresh-update` ve
`--rollback` korur (kapalı kurulum güncellemeyle kendiliğinden açılmaz; tercihi olmayan eski bir
sürümden yükseltme kapalı başlar). Açıkken iki root birimi kurulur: `sap-refresh-updater.path`
(`/var/lib/sap-refresh/data/updates/request.json` dosyasını izler) ve `sap-refresh-updater.service`
(oneshot: `sap-refresh-update --apply-request`). Kapatınca birimler durdurulup kaldırılır ve
bekleyen istek/paket silinir. Root tarafı da conf'ta kapalıysa isteği reddedip siler.

Yönetim > Güncelleme'de paket, sha256 özeti ve parola girilir. Root tarafı istek ve pakete
güvenmez: istek dizinindeki her dosya işlemi servis kullanıcısının yetkisiyle yapılır; istek tek
satır, sabit alanlar (ek alan reddedilir); paket normal dosya olmalı (sembolik bağ reddedilir),
root'a ait geçici dizine kopyalanır, boyut (300 MB) ve sha256 kopya üzerinde yeniden denetlenir,
sonra yukarıdaki güncelleme akışı (yedek, sağlık denetimi, otomatik geri dönüş) çalışır. Önce
yüklenen paket, en son istek silinir; sonuç sayfada ve işlem kaydında görünür.

**Risk:** rol yoktur; arayüze giriş yapabilen her kullanıcı güncelleme yükleyebilir ve güncelleme
root olarak kurulur. **Parola denetimi yalnızca web tarafındadır; web süreci (`saprefresh`
kullanıcısı) ele geçirilirse saldırgan parola bilmeden güncelleme isteği bırakıp root olabilir.
Paket imzası doğrulanmaz.** Gerekmiyorsa kapalı tutun; açarsanız özeti ayrı bir kanaldan doğrulayın
ve kullanıcı listesini dar tutun.

**Kurtarma:** istek kaldırılamazsa (ör. `request.json` silinemeyen bir şeye dönüşmüşse) güncelleyici
`sap-refresh-updater.path`'i durdurur ve günlüğe komutu yazar:
`sudo rm -rf -- /var/lib/sap-refresh/data/updates/request.json && sudo systemctl start sap-refresh-updater.path`
(günlük: `journalctl -u sap-refresh-updater.service`).

Eski sürüme `--rollback` ile dönülürse ve o sürüm bu birimleri bilmiyorsa birimler durdurulup
kaldırılır. Birimler `ConditionPathExists` ile yalnızca onları bilen sürüm kuruluyken çalışır.

## Geri dönüş

```sh
sudo sap-refresh-update --rollback              # yalnızca kod: önceki sürüm
sudo sap-refresh-update --rollback --restore-db # veritabanını da o sürümden alınan yedeğe döndür
```

Yeni sürüm veritabanı şemasını yükselttiyse eski sürüm "veritabanı daha yeni bir sürümle
oluşturulmuş" hatasıyla açılmaz; o durumda `--restore-db` kullanın (yedekten sonraki kayıtlar
kaybolur).

Kullanıcı durumu sütunları (Kapalı, parola değiştirmeli, son giriş) şema sürümünü artırmaz:
Yönetim ekranından önceki bir sürüme `--rollback` ile (`--restore-db` olmadan) dönülebilir. O
sürümde **Kapalı kullanıcılar yeniden girebilir ve ilk girişte zorunlu parola değişimi
uygulanmaz**; dönüşten sonra bu kullanıcıları denetleyin (gerekirse `sap-refresh user passwd`).
Yeni sürüme yeniden geçince durumları geri gelir.

## Kaldırma

```sh
sudo /opt/sap-refresh/current/uninstall.sh          # veri ve kullanıcı korunur
sudo /opt/sap-refresh/current/uninstall.sh --purge  # veri dizini ve kullanıcı da silinir
```
