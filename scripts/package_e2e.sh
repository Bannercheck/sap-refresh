#!/bin/bash
# Paketin uçtan uca sınaması (root gerekmez, systemd'siz): derle -> geçici köke kur ->
# kullanıcı ekle -> TLS ile sun -> meşgulken güncelleme reddi -> güncelle -> bozuk paketle
# güncelle (otomatik geri dönüş) -> güncelleme sırasında SIGINT (geri dönüş) -> --rollback ->
# aynı sürümle güncelleme reddi -> yapılandırma/yol denetimleri -> RFC SDK (--rfcsdk var/yok,
# güncelleme ve geri dönüşte korunması) -> kaldırma. Parola rastgele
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

echo
echo "UÇTAN UCA: TAMAM"
