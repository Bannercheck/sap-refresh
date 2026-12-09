#!/bin/bash
# Paketin uçtan uca sınaması (root gerekmez, systemd'siz): derle -> geçici köke kur ->
# kullanıcı ekle -> TLS ile sun -> güncelle -> bozuk paketle güncelle (otomatik geri dönüş)
# -> --rollback. Parola rastgele üretilir ve hiçbir yere yazdırılmaz.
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

step "kurulum: install.sh --root --no-systemd --no-user"
mkdir -p "$WORK/x1"
tar -xzf "$PKG1" -C "$WORK/x1"
"$WORK/x1/sap-refresh-$V1/install.sh" --root "$R" --no-systemd --no-user </dev/null
cert_sum=$(sha256sum "$TLS/cert.pem")
"$WORK/x1/sap-refresh-$V1/install.sh" --root "$R" --no-systemd --no-user </dev/null >/dev/null
[[ $(sha256sum "$TLS/cert.pem") == "$cert_sum" ]] || fail "yeniden kurulum sertifikayı değiştirdi"
echo "yeniden kurulum: sertifika değişmedi"
[[ $(stat -c %a "$TLS/key.pem") == 600 ]] || fail "anahtar izni 600 değil"
openssl x509 -in "$TLS/cert.pem" -noout -subject -ext subjectAltName 2>/dev/null | sed 's/^/  /' || true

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

step "güncelleme: $V1 -> $V2"
"$UPD" --root "$R" --no-systemd "$PKG2"
echo "healthz: $(healthz)"
wait_version "$V2" || fail "güncelleme sonrası sürüm $V2 değil"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı güncellemede kayboldu"
echo "kullanıcı hâlâ var: e2e"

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

step "--rollback: $V2 -> $V1"
"$UPD" --root "$R" --no-systemd --rollback
wait_version "$V1" || fail "rollback sonrası $V1 değil"
echo "healthz: $(healthz)"
env -i "$SR" user list | grep -qx e2e || fail "kullanıcı rollback'te kayboldu"

step "--status"
"$UPD" --root "$R" --no-systemd --status

echo
echo "UÇTAN UCA: TAMAM"
