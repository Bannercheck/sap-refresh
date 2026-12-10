# Otomatik paket (GitHub Actions)

İş akışı: `.github/workflows/paket.yml`.

## Nasıl çalışır

`main`'e her commit (push) şu sırayla işler:

1. **Testler**: Python 3.12, `pyproject.toml` bağımlılıkları + `pytest`, `python -m pytest -q`.
2. **Paket**: testler geçerse `scripts/build_package.sh` (uv ile taşınabilir Python, GLIBC
   taraması, öz denetim). Çıktı: `sap-refresh-<sürüm>-linux-x86_64.tar.gz` ve `.sha256`.
3. **Yayın**: paket ve `.sha256` hem koşunun artifact'ı olarak yüklenir hem de bir GitHub Release
   açılır. Etiket `paket-<sürüm>` (sürümdeki `+` yerine `-`), ad "SAP refresh <sürüm>". Sürüm
   `pyproject.toml` sürümü + `+<commit kısa özeti>` biçimindedir (ör. `0.1.0+d49d3f7`).

Aynı dalda yeni bir commit gelirse eski koşu iptal edilir.

## Paketi indirme ve kurma

Deponun **Releases** sayfasından son `SAP refresh <sürüm>` kaydını açın; `.tar.gz` ve `.sha256`
dosyalarını indirin (ya da Actions'ta koşunun "Artifacts" bölümünden `sap-refresh-paket`).
Release gövdesinde sha256 özeti ve güncelleme komutu yazar. Sunucuda:

```sh
sha256sum -c sap-refresh-<sürüm>-linux-x86_64.tar.gz.sha256
sudo sap-refresh-update --sha256 <özet> sap-refresh-<sürüm>-linux-x86_64.tar.gz
```

İlk kurulum için paketi açıp `sudo ./install.sh` (bkz. `KURULUM.md`).

## Pull request'ler

PR'larda yalnızca testler çalışır; paket derlenmez, release açılmaz. Testler yalnızca okuma
yetkisiyle çalışır; fork'tan gelen PR'lar depoya yazamaz.

## Başarısız koşu

Testler düşerse paket ve release adımları hiç çalışmaz; önceki release'ler olduğu gibi kalır.
Paket derlemesi (ör. GLIBC sınırı, öz denetim) düşerse release açılmaz. Nedeni Actions
sekmesinde koşunun günlüğündedir. Düzeltip yeni commit gönderin; aynı commit için koşuyu
yeniden çalıştırmak, release zaten açıldıysa "etiket var" hatası verir.

## Katkıcılar için

`main`'e doğrudan değil, PR ile gönderin: önce PR'da testler geçsin, birleştirince paket çıksın.
Depo ayarlarında `main` için dal koruması (PR zorunlu, `test` işi geçmeli) önerilir.

## Sınırlar

- Paket **imzasız**dır: sha256 yalnızca bütünlüğü gösterir. Özeti Releases sayfasından (ayrı
  kanaldan) doğrulayın.
- Arayüz denetimi (`scripts/ui_check.js`, Playwright) CI'da çalışmaz (uzun sürer, tarayıcı
  kurulumu gerekir); arayüz değişikliğinde yerelde çalıştırın.
- `scripts/package_e2e.sh` (kurulum/güncelleme uçtan uca) CI'da çalışmaz; yerelde çalıştırın.
- Her koşu GitHub Actions dakikası harcar (özel depolarda kotadan düşer); paket işi uv ile
  Python ve bağımlılıkları her seferinde indirir.
