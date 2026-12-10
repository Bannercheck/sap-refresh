#!/bin/bash
# Paketin uçtan uca sınaması (root gerekmez, systemd'siz): derle -> geçici köke kur ->
# kullanıcı ekle -> TLS ile sun -> meşgulken güncelleme reddi -> güncelle -> bozuk paketle
# güncelle (otomatik geri dönüş) -> güncelleme sırasında SIGINT (geri dönüş) -> --rollback ->
# aynı sürümle güncelleme reddi -> yapılandırma/yol denetimleri -> RFC SDK (--rfcsdk var/yok,
# güncelleme ve geri dönüşte korunması) -> arayüzden güncelleme isteği (--apply-request: ek
# alanlı/bozuk/sembolik bağ istek, sembolik bağ ve sonradan değiştirilmiş paket reddi, geçerli
# istek, bozuk paketle geri dönüş; her durumda istek ve paket silinir, sonuç yazılır) ->
# kaldırma -> eski sürümden (393bf10, birimsiz) sahte systemctl ile yükseltme: arayüzden güncelleme
# varsayılan kapalı; --web-update birimleri kurar; tercih güncellemede ve geri dönüşte korunur;
# birimleri bilmeyen sürüme --rollback'te kaldırılır; --no-web-update kaldırır; kapalıyken
# --apply-request reddeder. Parola rastgele
# üretilir ve hiçbir yere yazdırılmaz.
#
#   scripts/package_e2e.sh            # geçici dizin: $TMPDIR altında, sonda silinir
#
# Ortam: E2E_KEEP=1 geçici dizini silmez (sertifika anahtarı içerir; işiniz bitince silin).
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/sap-refresh-e2e.XXXXXX")
R=$WORK/root
LOG=$WORK/serve.log
PIDFILE=$WORK/serve.pid
step() { echo; echo "### $*"; }
fail() { echo "BAŞARISIZ: $*" >&2; [[ -f $LOG ]] && tail -n 20 "$LOG" >&2; exit 1; }

stop_server() {
  if [[ -f $PIDFILE ]]; then
    local pid
    pid=$(<"$PIDFILE")
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
    kill -9 "$pid" 2>/dev/null || true
    rm -f "$PIDFILE"
  fi
}
cleanup() {
  stop_server
  if [[ ${E2E_KEEP:-0} == 1 ]]; then echo "geçici dizin korundu: $WORK"; else rm -rf "$WORK"; fi
}
trap cleanup EXIT

PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
export SAP_REFRESH_PORT=$PORT
SR=$R/usr/local/bin/sap-refresh
UPD=$R/usr/local/bin/sap-refresh-update
TLS=$R/var/lib/sap-refresh/tls
# sap-refresh-update --no-systemd kipinde servis yerine bu kancalar çalışır.
export SAP_REFRESH_START_CMD="setsid env -i '$SR' serve --host 127.0.0.1 --port $PORT --tls-cert '$TLS/cert.pem' --tls-key '$TLS/key.pem' >>'$LOG' 2>&1 </dev/null & echo \$! >'$PIDFILE'"
# Kancalar bash -c ile çalışır; tırnaklar bilerek metnin parçası.
# shellcheck disable=SC2089,SC2090
SAP_REFRESH_STOP_CMD="$(declare -f stop_server); PIDFILE='$PIDFILE'; stop_server"
# shellcheck disable=SC2090
export SAP_REFRESH_STOP_CMD

healthz() { curl -sk --max-time 3 "https://127.0.0.1:$PORT/healthz"; }
wait_version() {  # wait_version <sürüm>
  for _ in $(seq 60); do
    if [[ $(healthz 2>/dev/null) == "{\"status\":\"ok\",\"version\":\"$1\"}" ]]; then return 0; fi
    sleep 0.5
  done
  return 1
}

step "1. paket derleniyor (v1)"
DIST1=$WORK/dist1
DIST_DIR=$DIST1 "$REPO/scripts/build_package.sh" 2>&1 | grep -E '^(Sürüm|Öz denetim|Paket|  ELF|[0-9a-f]{64})'
PKG1=$(ls "$DIST1"/*.tar.gz)
V1=$(basename "$PKG1" -linux-x86_64.tar.gz); V1=${V1#sap-refresh-}

step "2. paket derleniyor (v2, SAP_REFRESH_VERSION=9.9.9)"
DIST2=$WORK/dist2
SAP_REFRESH_VERSION=9.9.9 DIST_DIR=$DIST2 "$REPO/scripts/build_package.sh" 2>&1 | grep -E '^(Sürüm|Öz denetim|Paket)'
PKG2=$(ls "$DIST2"/*.tar.gz)
V2=$(basename "$PKG2" -linux-x86_64.tar.gz); V2=${V2#sap-refresh-}

step "bozuk paket (açılışta hata veren) hazırlanıyor"
B=$WORK/bozuk
mkdir -p "$B"
tar -xzf "$PKG2" -C "$B"
VB="$V2.bozuk"
mv "$B/sap-refresh-$V2" "$B/sap-refresh-$VB"
echo "$VB" > "$B/sap-refresh-$VB/VERSION"
echo 'raise SystemExit("bozuk paket: açılış hatası")' >> "$B/sap-refresh-$VB/app/web/main.py"
PKGB=$B/sap-refresh-$VB-linux-x86_64.tar.gz
tar -C "$B" -czf "$PKGB" "sap-refresh-$VB"
( cd "$B" && sha256sum "$(basename "$PKGB")" > "$(basename "$PKGB").sha256" )

# repack <kaynak paket> <kaynak sürüm> <yeni VERSION> <dizin>: aynı içerik, başka sürüm adı
repack() {
  local d=$4 name="sap-refresh-$3"
  mkdir -p "$d"
  tar -xzf "$1" -C "$d"
  mv "$d/sap-refresh-$2" "$d/$name"
  echo "$3" > "$d/$name/VERSION"
  tar -C "$d" -czf "$d/$name-linux-x86_64.tar.gz" "$name"
  ( cd "$d" && sha256sum "$name-linux-x86_64.tar.gz" > "$name-linux-x86_64.tar.gz.sha256" )
  echo "$d/$name-linux-x86_64.tar.gz"
}
VS="$V2.sinyal"
PKGS=$(repack "$PKG2" "$V2" "$VS" "$WORK/sinyal")
PKGD=$(repack "$PKG2" "$V2" ".gizli" "$WORK/nokta")

step "kurulum: install.sh --root --no-systemd --no-user"
mkdir -p "$WORK/x1"
tar -xzf "$PKG1" -C "$WORK/x1"
"$WORK/x1/sap-refresh-$V1/install.sh" --root "$R" --no-systemd --no-user </dev/null 2>&1 | tee "$WORK/kurulum.out"
cert_sum=$(sha256sum "$TLS/cert.pem")
"$WORK/x1/sap-refresh-$V1/install.sh" --root "$R" --no-systemd --no-user </dev/null >/dev/null
[[ $(sha256sum "$TLS/cert.pem") == "$cert_sum" ]] || fail "yeniden kurulum sertifikayı değiştirdi"
echo "yeniden kurulum: sertifika değişmedi"
[[ $(stat -c %a "$TLS/key.pem") == 600 ]] || fail "anahtar izni 600 değil"
openssl x509 -in "$TLS/cert.pem" -noout -subject -ext subjectAltName 2>/dev/null | sed 's/^/  /' || true

step "kurulum işaretleri ve birim"
[[ -f $R/opt/sap-refresh/.sap-refresh-install && -f $R/var/lib/sap-refresh/.sap-refresh-state ]] \
  || fail "işaret dosyaları yok"
[[ $(stat -c %a "$R/var/lib/sap-refresh") == 700 ]] || fail "veri dizini 700 değil"
UNITF=$R/etc/systemd/system/sap-refresh.service
{ grep -q '^PrivateDevices=yes$' "$UNITF" && grep -q '^RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX$' "$UNITF"; } \
  || fail "birimde sıkılaştırma yok"
! grep -qE '^(User|Group)=' "$UNITF" || fail "--no-user birimine User=/Group= yazıldı"
echo "işaretler var; birim sıkılaştırılmış, --no-user: User=/Group= yok"
mkdir -p "$WORK/yabanci/opt/baska" && echo x > "$WORK/yabanci/opt/baska/dosya"
rc=0; SAP_REFRESH_PREFIX=/opt/baska "$WORK/x1/sap-refresh-$V1/install.sh" --root "$WORK/yabanci" \
  --no-systemd --no-user </dev/null >/dev/null 2>"$WORK/yabanci.err" || rc=$?
{ ((rc != 0)) && grep -q "sap-refresh kurulumu değil" "$WORK/yabanci.err"; } || fail "işaretsiz dolu dizine kuruldu"
rc=0; SAP_REFRESH_PREFIX=/opt "$WORK/x1/sap-refresh-$V1/install.sh" --root "$WORK/yabanci" \
  --no-systemd --no-user </dev/null >/dev/null 2>&1 || rc=$?
((rc != 0)) || fail "/opt kabul edildi"
rc=0; SAP_REFRESH_STATE_DIR='/var/lib/a b' "$WORK/x1/sap-refresh-$V1/install.sh" --root "$WORK/yabanci" \
  --no-systemd --no-user </dev/null >/dev/null 2>&1 || rc=$?
((rc != 0)) || fail "boşluklu yol kabul edildi"
rc=0; SAP_REFRESH_STATE_DIR=/opt/sap-refresh/veri "$WORK/x1/sap-refresh-$V1/install.sh" --root "$WORK/yabanci" \
  --no-systemd --no-user </dev/null >/dev/null 2>"$WORK/icice.err" || rc=$?
{ ((rc != 0)) && grep -q "iç içe" "$WORK/icice.err"; } || fail "iç içe kod/veri dizini kabul edildi"
rc=0; SAP_REFRESH_STATE_DIR=/opt/sap-refresh "$R/opt/sap-refresh/current/uninstall.sh" --root "$R" \
  --no-systemd --no-user --purge >/dev/null 2>"$WORK/icice2.err" || rc=$?
{ ((rc != 0)) && grep -q "iç içe" "$WORK/icice2.err"; } || fail "uninstall iç içe dizini kabul etti"
[[ -d $R/opt/sap-refresh/current/app ]] || fail "uninstall reddederken bir şey sildi"
echo "yabancı dizin, /opt, boşluklu yol ve iç içe kod/veri dizini reddedildi"

step "RFC SDK yok: uyarı, kurulum sürer, birimde SAPNWRFC_HOME yok, istenen yol hatırlanır"
INST="$WORK/x1/sap-refresh-$V1/install.sh"
CONFF=$R/etc/sap-refresh/sap-refresh.conf
PYI=$R/opt/sap-refresh/current/python/bin/python3
DB=$R/var/lib/sap-refresh/data/state.db
conf_sdk() { grep -qx ": \"\${SAP_REFRESH_RFCSDK:=$1}\"" "$CONFF"; }
grep -q "RFC SDK bulunamadı: /usr/local/sap/nwrfcsdk/lib/libsapnwrfc.so yok" "$WORK/kurulum.out" \
  || fail "SDK yokken uyarı yazılmadı"
! grep -q '^Environment=SAPNWRFC_HOME' "$UNITF" || fail "SDK yokken birime SAPNWRFC_HOME yazıldı"
conf_sdk /usr/local/sap/nwrfcsdk || fail "conf'ta varsayılan SDK yolu yok"
rc=0; "$INST" --root "$R" --no-systemd --no-user --rfcsdk /opt/nwrfcsdk </dev/null >"$WORK/sdk-yok.out" 2>&1 || rc=$?
{ ((rc == 0)) && grep -q "RFC SDK bulunamadı: /opt/nwrfcsdk/lib/libsapnwrfc.so" "$WORK/sdk-yok.out"; } \
  || fail "--rfcsdk olmayan yol: çıkış $rc ya da uyarı yok"
conf_sdk /opt/nwrfcsdk || fail "istenen (henüz olmayan) SDK yolu conf'a yazılmadı"
! grep -q '^Environment=SAPNWRFC_HOME' "$UNITF" || fail "bulunmayan SDK birime yazıldı"
! grep -q "birim değişti" "$WORK/sdk-yok.out" || fail "birim değişmediği halde yeniden başlatma kararı verildi"
"$INST" --root "$R" --no-systemd --no-user </dev/null >"$WORK/sdk-yok2.out" 2>&1
grep -q "RFC SDK bulunamadı: /opt/nwrfcsdk/lib/libsapnwrfc.so" "$WORK/sdk-yok2.out" \
  || fail "--rfcsdk'sız yeniden kurulum istenen yolu unuttu"
for bad in 'opt/göreli' '/opt/a%h'; do
  rc=0; "$INST" --root "$R" --no-systemd --no-user --rfcsdk "$bad" </dev/null >/dev/null 2>&1 || rc=$?
  ((rc != 0)) || fail "--rfcsdk $bad kabul edildi"
done
rc=0; SAP_REFRESH_STATE_DIR='/var/lib/a%i' "$INST" --root "$WORK/yabanci" --no-systemd --no-user \
  </dev/null >/dev/null 2>&1 || rc=$?
((rc != 0)) || fail "% içeren veri dizini kabul edildi"
rc=0; env -i "$SR" rfcsdk >"$WORK/sdk-cli.out" || rc=$?
{ ((rc == 1)) && grep -q "RFC SDK: Eksik" "$WORK/sdk-cli.out"; } || fail "sap-refresh rfcsdk Eksik demedi"
echo "uyarı verildi, kurulum sürdü (çıkış 0); istenen yol conf'ta; göreli ve % içeren yol reddedildi; CLI: Eksik"

step "RFC SDK gelir, birim değişir, adım çalışıyor: yeniden başlatma yok, uyarı"
mkdir -p "$R/opt/nwrfcsdk/lib"
echo "sahte" > "$R/opt/nwrfcsdk/lib/libsapnwrfc.so"
BUSY_RID=$("$PYI" -I -c 'import sys; from app.engine.store import Store
s = Store(sys.argv[1]); r = s.create_run("XYZ", [("a", "pre")]); s.set_step(r, "a", "pre", "running"); print(r)' "$DB")
"$INST" --root "$R" --no-systemd --no-user </dev/null >"$WORK/sdk-var.out" 2>&1 || fail "SDK ile yeniden kurulum başarısız"
grep -q "RFC SDK bulundu: /opt/nwrfcsdk" "$WORK/sdk-var.out" || fail "SDK bulundu notu yok"
grep -q "birim değişti ama çalışan adım var; servis yeniden başlatılmadı. Adım bitince servisi şu komutla yeniden başlatın: systemctl restart sap-refresh" \
  "$WORK/sdk-var.out" || fail "meşgulken yeniden başlatma uyarısı yok"
sdk_ok() {  # birim ve conf SDK ayarını taşıyor mu
  grep -qx "Environment=SAPNWRFC_HOME=$R/opt/nwrfcsdk" "$UNITF" && conf_sdk /opt/nwrfcsdk
}
sdk_ok || fail "birim ya da conf'ta SDK ayarı yok"
"$PYI" -I -c 'import sys; from app.engine.store import Store
s = Store(sys.argv[1]); r = int(sys.argv[2]); s.set_step(r, "a", "pre", "ok"); s.set_run_state(r, "DONE")' "$DB" "$BUSY_RID"
echo "birim ve conf yazıldı; çalışan adım varken servis yeniden başlatılmadı, uyarı verildi"

step "birim değişir, boşta: yeniden başlatma kararı; birim aynıysa karar yok"
"$INST" --root "$R" --no-systemd --no-user --rfcsdk /opt/baska-sdk </dev/null >"$WORK/sdk-bos.out" 2>&1
grep -q "birim değişti; systemd yok (--no-systemd): servis çalışıyorsa şu komutla yeniden başlatın" "$WORK/sdk-bos.out" \
  || fail "boştayken birim değişince karar notu yok"
"$INST" --root "$R" --no-systemd --no-user --rfcsdk /opt/nwrfcsdk </dev/null >"$WORK/sdk-bos2.out" 2>&1
grep -q "birim değişti; systemd yok" "$WORK/sdk-bos2.out" || fail "SDK geri gelince karar notu yok"
sdk_ok || fail "SDK ayarı geri gelmedi"
"$INST" --root "$R" --no-systemd --no-user </dev/null >"$WORK/sdk-ayni.out" 2>&1
! grep -q "birim değişti" "$WORK/sdk-ayni.out" || fail "birim aynıyken yeniden başlatma kararı verildi"
sdk_ok || fail "--rfcsdk'sız yeniden kurulum SDK ayarını sildi"
rc=0; env -i "$SR" rfcsdk >"$WORK/sdk-cli.out" || rc=$?
{ ((rc == 1)) && grep -q "RFC SDK: Bozuk" "$WORK/sdk-cli.out" && grep -q "yol: $R/opt/nwrfcsdk" "$WORK/sdk-cli.out"; } \
  || fail "sarmalayıcı SAPNWRFC_HOME'u geçirmedi ya da durum Bozuk değil"
sed -n '/^Environment=SAPNWRFC_HOME/p' "$UNITF" | sed 's/^/  birim: /'
echo "boşta: karar notu verildi; birim aynıyken karar yok; CLI: Bozuk (çıkış 1)"

step "sarmalayıcı: env -i sap-refresh version"
got=$(env -i "$SR" version)
echo "$got"
[[ $got == "$V1" ]] || fail "sürüm $got, beklenen $V1"

step "kullanıcı ekleme (parola stdin'den, yazdırılmaz)"
PW=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20)
printf '%s\n%s\n' "$PW" "$PW" | setsid env -i "$SR" user add e2e 2>/dev/null
unset PW
env -i "$SR" user list

step "sunucu (TLS, 127.0.0.1:$PORT)"
bash -c "$SAP_REFRESH_START_CMD"
wait_version "$V1" || fail "healthz $V1 göstermedi"
echo "healthz: $(healthz)"
code=$(curl -sk -o /dev/null -w '%{http_code}' "https://127.0.0.1:$PORT/login")
echo "/login: $code"
[[ $code == 200 ]] || fail "/login $code"

step "meşgulken güncelleme reddi: servis hiç durmamalı"
RID1=$("$PYI" -I -c 'import sys; from app.engine.store import Store
s = Store(sys.argv[1]); r = s.create_run("XYZ", [("a", "pre")]); s.set_step(r, "a", "pre", "running"); print(r)' "$DB")
pid_before=$(<"$PIDFILE")
rc=0
"$UPD" --root "$R" --no-systemd "$PKG2" >"$WORK/mesgul.out" 2>&1 || rc=$?
sed 's/^/  /' "$WORK/mesgul.out"
((rc != 0)) || fail "meşgulken güncelleme kabul edildi"
{ grep -q "devam eden çalıştırma var" "$WORK/mesgul.out" && grep -q "İlerle ile sürdürün" "$WORK/mesgul.out"; } \
  || fail "meşgul nedeni ya da ipucu yazılmadı"
{ [[ $(<"$PIDFILE") == "$pid_before" ]] && kill -0 "$pid_before"; } || fail "meşgulken servis durduruldu"
wait_version "$V1" || fail "meşgul reddinden sonra servis ayakta değil"

[[ ! -e $R/opt/sap-refresh/releases/$V2 ]] || fail "meşgulken sürüm dizini açıldı"
"$PYI" -I -c 'import sys; from app.engine.store import Store
s = Store(sys.argv[1]); r = int(sys.argv[2]); s.set_step(r, "a", "pre", "ok"); s.set_run_state(r, "DONE")' "$DB" "$RID1"
echo "reddedildi; servis süreci değişmedi (pid $pid_before)"

step "güncelleme: $V1 -> $V2"
"$UPD" --root "$R" --no-systemd "$PKG2"
echo "healthz: $(healthz)"
wait_version "$V2" || fail "güncelleme sonrası sürüm $V2 değil"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı güncellemede kayboldu"
echo "kullanıcı hâlâ var: e2e"
sdk_ok || fail "güncelleme RFC SDK ayarını korumadı"
echo "RFC SDK ayarı (birim ve conf) korundu"

step "bozuk paketle güncelleme: $V2 -> $VB (geri dönüş beklenir)"
rc=0
"$UPD" --root "$R" --no-systemd "$PKGB" 2>&1 | tee "$WORK/bozuk.out" || rc=$?
echo "çıkış kodu: $rc"
((rc != 0)) || fail "bozuk paket kabul edildi"
grep -q "sürümüne ve yedeğe dönülüyor" "$WORK/bozuk.out" || fail "otomatik geri dönüş çalışmadı"
grep -m1 'bozuk paket' "$LOG" | sed 's/^/  günlük: /' || true
wait_version "$V2" || fail "geri dönüşten sonra $V2 ayakta değil"
echo "healthz: $(healthz)"
[[ ! -e $R/opt/sap-refresh/releases/$VB ]] || fail "bozuk sürüm dizini kaldı"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı geri dönüşte kayboldu"

step "güncelleme sırasında SIGINT: $V2 -> $VS (geri dönüş beklenir)"
rc=0
# Yeni sürüm başlatıldıktan hemen sonra güncelleyiciye SIGINT (kanca bash -c ile çalışır).
SAP_REFRESH_START_CMD="$SAP_REFRESH_START_CMD; kill -INT \$PPID" \
  "$UPD" --root "$R" --no-systemd "$PKGS" >"$WORK/sinyal.out" 2>&1 || rc=$?
sed 's/^/  /' "$WORK/sinyal.out"
echo "çıkış kodu: $rc"
((rc == 130)) || fail "SIGINT sonrası çıkış kodu $rc (beklenen 130)"
{ grep -q "Kesildi (INT)" "$WORK/sinyal.out" && grep -q "sürümüne ve yedeğe dönülüyor" "$WORK/sinyal.out"; } \
  || fail "SIGINT sonrası geri dönüş çalışmadı"
wait_version "$V2" || fail "SIGINT sonrası $V2 ayakta değil"
[[ $(readlink "$R/opt/sap-refresh/current") == "releases/$V2" ]] || fail "current $V2 değil"
[[ ! -e $R/opt/sap-refresh/releases/$VS ]] || fail "yarım kalan sürüm dizini kaldı"
cmp -s "$UPD" "$R/opt/sap-refresh/releases/$V2/sap-refresh-update" || fail "güncelleyici eski haline dönmedi"
# shellcheck disable=SC2016  # $ bilerek düz metin
grep -qx ': "${SAP_REFRESH_SYSTEMD:=0}"' "$R/etc/sap-refresh/sap-refresh.conf" || fail "conf SYSTEMD değeri değişti"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı SIGINT sonrası kayboldu"
echo "healthz: $(healthz)"

step "meşgulken --rollback reddi: servis hiç durmamalı"
RID=$("$PYI" -I -c 'import sys; from app.engine.store import Store
s = Store(sys.argv[1]); r = s.create_run("XYZ", [("a", "pre")]); s.set_step(r, "a", "pre", "running"); print(r)' "$DB")
pid_before=$(<"$PIDFILE")
rc=0
"$UPD" --root "$R" --no-systemd --rollback >"$WORK/mesgul2.out" 2>&1 || rc=$?
sed 's/^/  /' "$WORK/mesgul2.out"
{ ((rc != 0)) && grep -q "İlerle ile sürdürün" "$WORK/mesgul2.out"; } || fail "meşgulken --rollback kabul edildi"
[[ $(<"$PIDFILE") == "$pid_before" ]] || fail "meşgulken --rollback servisi durdurdu"
"$PYI" -I -c 'import sys; from app.engine.store import Store
s = Store(sys.argv[1]); r = int(sys.argv[2]); s.set_step(r, "a", "pre", "ok"); s.set_run_state(r, "DONE")' "$DB" "$RID"
echo "reddedildi; servis süreci değişmedi (pid $pid_before)"

step "--rollback: $V2 -> $V1"
"$UPD" --root "$R" --no-systemd --rollback
wait_version "$V1" || fail "rollback sonrası $V1 değil"
echo "healthz: $(healthz)"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı rollback'te kayboldu"
sdk_ok || fail "--rollback RFC SDK ayarını korumadı"

step "aynı sürümle güncelleme reddi"
for p in "$PKG1" "$PKG2"; do
  rc=0
  "$UPD" --root "$R" --no-systemd "$p" >"$WORK/ayni.out" 2>&1 || rc=$?
  sed 's/^/  /' "$WORK/ayni.out"
  ((rc != 0)) || fail "aynı sürüm kabul edildi: $p"
done
[[ -d $R/opt/sap-refresh/releases/$V2/app ]] || fail "önceki sürüm ($V2) silindi"
wait_version "$V1" || fail "red sonrası $V1 ayakta değil"
rc=0
"$UPD" --root "$R" --no-systemd "$PKGD" >"$WORK/nokta.out" 2>&1 || rc=$?
{ ((rc != 0)) && grep -q "VERSION geçersiz" "$WORK/nokta.out"; } || fail "noktayla başlayan sürüm kabul edildi"
echo "kurulu ve önceki sürümle güncelleme reddedildi; '.gizli' sürüm adı reddedildi"

step "yapılandırma dosyası denetimi"
CONF=$R/etc/sap-refresh/sap-refresh.conf
chmod 666 "$CONF"
rc=0; "$UPD" --root "$R" --no-systemd --status >/dev/null 2>"$WORK/conf.err" || rc=$?
chmod 644 "$CONF"
{ ((rc != 0)) && grep -q "yazılabilir" "$WORK/conf.err"; } || fail "grup/diğer yazılabilir conf okundu"
echo "grup/diğer yazılabilir sap-refresh.conf reddedildi"

step "--status"
"$UPD" --root "$R" --no-systemd --status

step "arayüzden güncelleme: --no-systemd kurulumda birim yok, işaret 0, istek dizini 700"
UPDDIR=$R/var/lib/sap-refresh/data/updates
# shellcheck disable=SC2016  # $ bilerek düz metin
grep -qx ': "${SAP_REFRESH_WEB_UPDATE:=0}"' "$CONFF" || fail "--no-systemd conf'ta WEB_UPDATE=0 yok"
[[ ! -e $R/etc/systemd/system/sap-refresh-updater.path ]] || fail "--no-systemd kurulumda updater birimi yazıldı"
[[ -d $UPDDIR && $(stat -c %a "$UPDDIR") == 700 ]] || fail "istek dizini yok ya da 700 değil"
echo "birim yok; WEB_UPDATE=0; $UPDDIR 700"

# request <paket> [istek satırına eklenecek ham metin]: paketi <sha>.tar.gz adıyla koyar ve
# web arayüzünün yazdığı biçimde istek bırakır.
request() {
  local sha
  sha=$(sha256sum "$1" | awk '{print $1}')
  cp "$1" "$UPDDIR/$sha.tar.gz"
  printf '{"format":1,"id":"%s","package":"%s.tar.gz","sha256":"%s","user":"e2e","time":"2026-12-10T10:00:00Z"%s}\n' \
    "$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')" "$sha" "$sha" "${2:-}" > "$UPDDIR/request.json"
  echo "$sha"
}
# Bu kök --no-systemd kurulu (arayüzden güncelleme kapalı); root tarafı akışını sınamak için
# açık kurulum ortam değişkeniyle taklit edilir (birimlerle açma aşağıda, sahte systemctl ile).
apply_req() {  # apply_req <ad> -> çıkış kodu $ARC, çıktı $WORK/<ad>.out
  ARC=0
  SAP_REFRESH_WEB_UPDATE=${WEB_ON-1} "$UPD" --root "$R" --no-systemd --apply-request >"$WORK/$1.out" 2>&1 || ARC=$?
  sed 's/^/  /' "$WORK/$1.out" | tail -n 6
}
result_field() { "$PYI" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$UPDDIR/result.json" "$1"; }
expect_result() {  # expect_result <durum> <ileti parçası>
  [[ -f $UPDDIR/result.json ]] || fail "sonuç dosyası yok"
  [[ $(result_field status) == "$1" ]] || fail "sonuç $(result_field status), beklenen $1"
  grep -q -- "$2" "$UPDDIR/result.json" || fail "sonuçta '$2' yok"
  [[ ! -e $UPDDIR/request.json && ! -L $UPDDIR/request.json ]] || fail "istek dosyası silinmedi"
  [[ -z $(find "$UPDDIR" -maxdepth 1 -name '*.tar.gz') ]] || fail "yüklenen paket silinmedi"
  "$PYI" -I -c 'import json,sys; d=json.load(open(sys.argv[1])); assert len(d["log"]) <= 40' "$UPDDIR/result.json" \
    || fail "sonuç günlüğü 40 satırı aşıyor"
  rm -f "$UPDDIR/result.json"
}
VR="$V2.istek"
PKGR=$(repack "$PKG2" "$V2" "$VR" "$WORK/istek")

step "istek: kurulumda kapalıyken (conf WEB_UPDATE=0) red, istek ve paket silinir"
request "$PKGR" >/dev/null
WEB_ON=0 apply_req kapali
((ARC != 0)) || fail "kapalı kurulumda istek kabul edildi"
expect_result reddedildi "bu kurulumda kapalı"

step "istek: request.json dizin → red, kaldırılır (sonsuz tetiklenme yok)"
mkdir -p "$UPDDIR/request.json/alt"
apply_req dizinistek
((ARC != 0)) || fail "dizin olan istek kabul edildi"
expect_result reddedildi "normal dosya değil"

step "istek: ek alanlı istek reddi (paket ve istek silinir)"
request "$PKGR" ',"ek":"x"' >/dev/null
apply_req ek
((ARC != 0)) || fail "ek alanlı istek kabul edildi"
expect_result reddedildi "beklenen biçimde değil"
wait_version "$V1" || fail "red sonrası $V1 ayakta değil"

step "istek: bozuk (JSON olmayan) istek reddi"
sha=$(request "$PKGR")
printf 'SHA=%s; rm -rf /\n' "$sha" > "$UPDDIR/request.json"
apply_req bozukistek
((ARC != 0)) || fail "bozuk istek kabul edildi"
expect_result reddedildi "beklenen biçimde değil"

step "istek: istek dosyası sembolik bağ → red"
request "$PKGR" >/dev/null
mv "$UPDDIR/request.json" "$WORK/gercek-istek.json"
ln -s "$WORK/gercek-istek.json" "$UPDDIR/request.json"
apply_req baglistek
((ARC != 0)) || fail "sembolik bağ istek kabul edildi"
[[ -f $WORK/gercek-istek.json ]] || fail "bağın hedefi silindi"
expect_result reddedildi "normal dosya değil"

step "istek: paket sembolik bağ → red (hedef silinmez)"
sha=$(request "$PKGR")
mv "$UPDDIR/$sha.tar.gz" "$WORK/hedef.tar.gz"
ln -s "$WORK/hedef.tar.gz" "$UPDDIR/$sha.tar.gz"
apply_req bagpaket
((ARC != 0)) || fail "sembolik bağ paket kabul edildi"
[[ -f $WORK/hedef.tar.gz ]] || fail "sembolik bağın hedefi silindi"
expect_result reddedildi "sembolik bağ reddedilir"

step "istek: yüklemeden sonra değiştirilmiş paket → red (özet kopya üzerinde)"
sha=$(request "$PKGR")
printf 'x' >> "$UPDDIR/$sha.tar.gz"
apply_req degisik
((ARC != 0)) || fail "değiştirilmiş paket kabul edildi"
expect_result reddedildi "kopya üzerinde"
[[ ! -e $R/opt/sap-refresh/releases/$VR ]] || fail "reddedilen sürüm kuruldu"
wait_version "$V1" || fail "red sonrası $V1 ayakta değil"

step "istek: geçerli istekle güncelleme $V1 -> $VR"
request "$PKGR" >/dev/null
apply_req iyi
((ARC == 0)) || fail "geçerli istek başarısız (çıkış $ARC)"
wait_version "$VR" || fail "istekle güncelleme sonrası $VR değil"
[[ $(result_field version) == "$VR" && $(result_field old_version) == "$V1" ]] || fail "sonuçta sürümler yanlış"
expect_result basarili "güncelleme tamam"
echo "healthz: $(healthz)"

step "istek: bozuk paketle geri dönüş ($VR -> $VB) ve sonuç dosyası"
request "$PKGB" >/dev/null
apply_req bozukpaket
((ARC != 0)) || fail "bozuk paket kabul edildi"
wait_version "$VR" || fail "geri dönüş sonrası $VR ayakta değil"
[[ $(result_field version) == "$VR" ]] || fail "geri dönüş sonucunda sürüm $VR değil"
expect_result geri_donuldu "dönülüyor"
[[ ! -e $R/opt/sap-refresh/releases/$VB ]] || fail "bozuk sürüm dizini kaldı"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı istekli güncellemede kayboldu"
echo "geri dönüldü; istek ve paket silindi; sonuç yazıldı"

step "kaldırma"
stop_server
rc=0; SAP_REFRESH_PREFIX=/opt/baska "$R/opt/sap-refresh/current/uninstall.sh" --root "$WORK/yabanci" \
  --no-systemd --no-user >/dev/null 2>"$WORK/kaldir.err" || rc=$?
((rc != 0)) && [[ -f $WORK/yabanci/opt/baska/dosya ]] || fail "işaretsiz dizin silindi"
cp "$R/opt/sap-refresh/current/uninstall.sh" "$WORK/uninstall.sh"
"$WORK/uninstall.sh" --root "$R" --no-systemd --no-user
[[ ! -e $R/opt/sap-refresh && -d $R/var/lib/sap-refresh/data ]] || fail "kaldırma kodu silmedi ya da veriyi sildi"
"$WORK/uninstall.sh" --root "$R" --no-systemd --no-user --purge
[[ ! -e $R/var/lib/sap-refresh ]] || fail "--purge veri dizinini silmedi"
echo "işaretsiz dizin silinmedi; kod, sonra veri kaldırıldı"

step "eski kurulumdan (birimsiz, systemd'li) yükseltme: sahte systemctl ile"
# Eski sürüm paketi: dist/ içinde varsa o, yoksa git'ten 393bf10 derlenir.
OLD_REV=393bf10
OLDPKG=$(ls "$REPO"/dist/sap-refresh-*+"$OLD_REV"-linux-x86_64.tar.gz 2>/dev/null | head -n1 || true)
if [[ -z $OLDPKG ]]; then
  mkdir -p "$WORK/eski-kaynak"
  git -C "$REPO" archive "$OLD_REV" | tar -x -C "$WORK/eski-kaynak"
  DIST_DIR=$WORK/eski-dist "$WORK/eski-kaynak/scripts/build_package.sh" 2>&1 | grep -E '^(Sürüm|Paket)'
  OLDPKG=$(ls "$WORK"/eski-dist/*.tar.gz)
fi
VO=$(basename "$OLDPKG" -linux-x86_64.tar.gz); VO=${VO#sap-refresh-}
echo "eski paket: $OLDPKG ($VO)"
R2=$WORK/root2
SR2=$R2/usr/local/bin/sap-refresh
UPD2=$R2/usr/local/bin/sap-refresh-update
UNITS2=$R2/etc/systemd/system
CONF2=$R2/etc/sap-refresh/sap-refresh.conf
TLS2=$R2/var/lib/sap-refresh/tls
FAKEBIN=$WORK/sahte-bin
FAKELOG=$WORK/systemctl.log
mkdir -p "$FAKEBIN"
: > "$FAKELOG"
# Sahte systemctl: çağrıları yazar; sap-refresh.service başlat/durdur kancaları çalıştırır.
cat > "$FAKEBIN/systemctl" <<'EOS'
#!/bin/bash
echo "systemctl $*" >> "$FAKE_SYSTEMCTL_LOG"
running() { [[ -f $FAKE_PIDFILE ]] && kill -0 "$(<"$FAKE_PIDFILE")" 2>/dev/null; }
case "$*" in
  "start sap-refresh.service") bash -c "$SAP_REFRESH_START_CMD" ;;
  "stop sap-refresh.service") bash -c "$SAP_REFRESH_STOP_CMD" ;;
  "restart sap-refresh.service") bash -c "$SAP_REFRESH_STOP_CMD"; bash -c "$SAP_REFRESH_START_CMD" ;;
  "enable --now sap-refresh.service") running || bash -c "$SAP_REFRESH_START_CMD" ;;
  "is-active --quiet sap-refresh.service"|"is-active sap-refresh.service") running ;;
esac
EOS
chmod 755 "$FAKEBIN/systemctl"
export FAKE_SYSTEMCTL_LOG=$FAKELOG FAKE_PIDFILE=$PIDFILE
export SAP_REFRESH_START_CMD="setsid env -i '$SR2' serve --host 127.0.0.1 --port $PORT --tls-cert '$TLS2/cert.pem' --tls-key '$TLS2/key.pem' >>'$LOG' 2>&1 </dev/null & echo \$! >'$PIDFILE'"
mkdir -p "$WORK/xo"
tar -xzf "$OLDPKG" -C "$WORK/xo"
PATH="$FAKEBIN:$PATH" "$WORK/xo/sap-refresh-$VO/install.sh" --root "$R2" --no-user </dev/null >"$WORK/eski-kurulum.out" 2>&1 \
  || { cat "$WORK/eski-kurulum.out"; fail "eski sürüm kurulamadı"; }
wait_version "$VO" || fail "eski sürüm ($VO) ayakta değil"
[[ ! -e $UNITS2/sap-refresh-updater.path ]] || fail "eski kurulumda updater birimi var"
echo "eski kurulum ayakta: $VO (birimsiz)"

units_on() {  # birimler kurulu, doğru ve etkin
  [[ -f $UNITS2/sap-refresh-updater.path && -f $UNITS2/sap-refresh-updater.service ]] || fail "updater birimleri yok"
  grep -qx "PathExists=$R2/var/lib/sap-refresh/data/updates/request.json" "$UNITS2/sap-refresh-updater.path" \
    || fail "path biriminde istek yolu yanlış"
  grep -qx "ExecStart=$UPD2 --apply-request" "$UNITS2/sap-refresh-updater.service" || fail "updater ExecStart yanlış"
  grep -qx "ConditionPathExists=$R2/opt/sap-refresh/current/sap-refresh-updater.service" "$UNITS2/sap-refresh-updater.service" \
    || fail "updater koşulu yok"
  grep -qx "systemctl enable --now sap-refresh-updater.path" "$FAKELOG" || fail "sap-refresh-updater.path etkinleştirilmedi"
  # shellcheck disable=SC2016  # $ bilerek düz metin
  grep -qx ': "${SAP_REFRESH_WEB_UPDATE:=1}"' "$CONF2" || fail "conf'ta WEB_UPDATE=1 yok"
}
units_off() {
  [[ ! -e $UNITS2/sap-refresh-updater.path && ! -e $UNITS2/sap-refresh-updater.service ]] || fail "updater birimleri duruyor"
  # shellcheck disable=SC2016  # $ bilerek düz metin
  grep -qx ': "${SAP_REFRESH_WEB_UPDATE:=0}"' "$CONF2" || fail "conf'ta WEB_UPDATE=0 yok"
}
INST2() { PATH="$FAKEBIN:$PATH" "$R2/opt/sap-refresh/current/install.sh" --root "$R2" --no-user "$@" </dev/null; }
V1R="$V1.r"; PKG1R=$(repack "$PKG1" "$V1" "$V1R" "$WORK/r1")
V1S="$V1.s"; PKG1S=$(repack "$PKG1" "$V1" "$V1S" "$WORK/s1")

step "eski güncelleyiciyle yükseltme $VO -> $V1: arayüzden güncelleme VARSAYILAN KAPALI"
: > "$FAKELOG"
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" "$PKG1" >"$WORK/yukselt.out" 2>&1 \
  || { cat "$WORK/yukselt.out"; fail "eski güncelleyiciyle yükseltme başarısız"; }
wait_version "$V1" || fail "yükseltme sonrası $V1 değil"
units_off
grep -q "arayüzden güncelleme kapalı; açmak için: install.sh --web-update" "$WORK/yukselt.out" || fail "kapalı bilgisi yazılmadı"
[[ $(stat -c %a "$R2/var/lib/sap-refresh/data/updates") == 700 ]] || fail "istek dizini 700 değil"
grep -q "SAP_REFRESH_CONF='$CONF2'" "$SR2" || fail "sarmalayıcı conf yolunu vermiyor"
echo "birim yok; conf işareti 0; istek dizini 700"

step "install.sh --web-update: birimler kurulur ve etkinleşir"
: > "$FAKELOG"
INST2 --web-update >"$WORK/web-ac.out" 2>&1 || { cat "$WORK/web-ac.out"; fail "--web-update başarısız"; }
units_on
grep -q "arayüzden güncelleme AÇIK" "$WORK/web-ac.out" || fail "açık bilgisi yazılmadı"
echo "birimler yazıldı ve etkinleştirildi; conf işareti 1"

step "yeni sürümde kullanıcı ekle ve kapat (şema sürümü artmamalı)"
PW=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20)
for u in e2e1 e2e2; do printf '%s\n%s\n' "$PW" "$PW" | setsid env -i "$SR2" user add "$u" 2>/dev/null; done
unset PW
env -i "$SR2" user disable e2e2 >/dev/null
env -i "$SR2" user list | sed 's/^/  /'

step "--rollback (restore-db'siz) $V1 -> $VO: eski sürüm yeni web.db'yi açar; birimler kaldırılır"
: > "$FAKELOG"
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" --rollback >"$WORK/geri2.out" 2>&1 \
  || { cat "$WORK/geri2.out"; fail "geri dönüş başarısız"; }
wait_version "$VO" || fail "geri dönüş sonrası $VO değil"
[[ ! -e $UNITS2/sap-refresh-updater.path && ! -e $UNITS2/sap-refresh-updater.service ]] || fail "birimler kaldırılmadı"
grep -qx "systemctl disable --now sap-refresh-updater.path" "$FAKELOG" || fail "path birimi durdurulmadı"
! grep -q "SAP_REFRESH_WEB_UPDATE" "$CONF2" || fail "eski conf'ta WEB_UPDATE kaldı"
cmp -s "$UPD2" "$R2/opt/sap-refresh/releases/$VO/sap-refresh-update" || fail "güncelleyici eski sürüme dönmedi"
[[ $(env -i "$SR2" user list | tr '\n' ' ') == "e2e1 e2e2 " ]] || fail "eski sürüm kullanıcıları listeleyemedi"
echo "eski sürüm sağlıklı ve kullanıcıları görüyor (Kapalı durumu eski sürümde uygulanmaz)"
echo "birimler durduruldu ve kaldırıldı; conf ve güncelleyici $VO sürümünün"

step "eski güncelleyiciyle başarısız yükseltme: eski güncelleyici geri döner, birim kalmaz"
VB1="$V1.bozuk"
B1=$WORK/bozuk1
mkdir -p "$B1"
tar -xzf "$PKG1" -C "$B1"
mv "$B1/sap-refresh-$V1" "$B1/sap-refresh-$VB1"
echo "$VB1" > "$B1/sap-refresh-$VB1/VERSION"
echo 'raise SystemExit("bozuk paket: açılış hatası")' >> "$B1/sap-refresh-$VB1/app/web/main.py"
PKGB1=$B1/sap-refresh-$VB1-linux-x86_64.tar.gz
tar -C "$B1" -czf "$PKGB1" "sap-refresh-$VB1"
rc=0
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" --sha256 "$(sha256sum "$PKGB1" | awk '{print $1}')" "$PKGB1" \
  >"$WORK/yukselt-bozuk.out" 2>&1 || rc=$?
((rc != 0)) || fail "bozuk paket kabul edildi"
wait_version "$VO" || fail "eski güncelleyicinin geri dönüşünden sonra $VO değil"
[[ ! -e $UNITS2/sap-refresh-updater.path ]] || fail "varsayılan kapalıyken birim kaldı"
! grep -q "SAP_REFRESH_WEB_UPDATE" "$CONF2" || fail "geri dönüşten sonra conf'ta WEB_UPDATE kaldı"
echo "eski sürüm ayakta; birim yok; conf eski"

step "tercih yokken yeniden yükseltme ($VO -> $V1R) kapalı; --web-update; güncelleme ($V1R -> $V1S) tercihi korur"
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" "$PKG1R" >"$WORK/yukselt2.out" 2>&1 \
  || { cat "$WORK/yukselt2.out"; fail "yeniden yükseltme başarısız"; }
wait_version "$V1R" || fail "$V1R ayakta değil"
units_off
: > "$FAKELOG"
INST2 --web-update >/dev/null 2>&1 || fail "--web-update başarısız"
units_on
: > "$FAKELOG"
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" "$PKG1S" >"$WORK/yukselt3.out" 2>&1 \
  || { cat "$WORK/yukselt3.out"; fail "$V1S güncellemesi başarısız"; }
wait_version "$V1S" || fail "$V1S ayakta değil"
units_on
: > "$FAKELOG"
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" --rollback >"$WORK/geri3.out" 2>&1 || fail "$V1R'ye geri dönüş başarısız"
wait_version "$V1R" || fail "$V1R ayakta değil"
units_on
echo "açık tercih güncellemede ve geri dönüşte korundu"

step "install.sh --no-web-update: birimler durur ve kalkar, bekleyen istek/paket silinir; root tarafı reddeder"
UPDDIR2=$R2/var/lib/sap-refresh/data/updates
echo '{}' > "$UPDDIR2/request.json"
cp "$PKG1R" "$UPDDIR2/$(printf 'a%.0s' {1..64}).tar.gz"
: > "$FAKELOG"
INST2 --no-web-update >/dev/null 2>&1 || fail "--no-web-update başarısız"
units_off
grep -qx "systemctl disable --now sap-refresh-updater.path" "$FAKELOG" || fail "path birimi durdurulmadı"
[[ -z $(ls -A "$UPDDIR2") ]] || fail "bekleyen istek/paket silinmedi: $(ls -A "$UPDDIR2")"
INST2 >/dev/null 2>&1 || fail "seçeneksiz yeniden kurulum başarısız"
units_off
sha=$(sha256sum "$PKG1S" | awk '{print $1}')
cp "$PKG1S" "$UPDDIR2/$sha.tar.gz"
printf '{"format":1,"id":"%s","package":"%s.tar.gz","sha256":"%s","user":"e2e","time":"2026-12-10T10:00:00Z"}\n' \
  "$(printf 'b%.0s' {1..32})" "$sha" "$sha" > "$UPDDIR2/request.json"
rc=0
PATH="$FAKEBIN:$PATH" "$UPD2" --root "$R2" --apply-request >"$WORK/kapali2.out" 2>&1 || rc=$?
((rc != 0)) && grep -q "bu kurulumda kapalı" "$WORK/kapali2.out" || fail "kapalı kurulumda istek reddedilmedi"
[[ -z $(find "$UPDDIR2" -maxdepth 1 \( -name request.json -o -name '*.tar.gz' \)) ]] || fail "reddedilen istek/paket silinmedi"
wait_version "$V1R" || fail "red sonrası $V1R ayakta değil"
stop_server
echo "kapatıldı; seçeneksiz kurulum kapalı tercihi korudu; root tarafı isteği reddedip sildi"

echo
echo "UÇTAN UCA: TAMAM"
