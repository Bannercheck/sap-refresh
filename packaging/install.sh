#!/bin/bash
# sap-refresh kurulumu (RHEL 8, root). Paketi açtığınız dizinden çalıştırın:
#
#   ./install.sh [--root <dizin>] [--no-systemd] [--no-user] [--helpers-only] [--rfcsdk <yol>]
#                [--web-update | --no-web-update]
#
# Yeniden çalıştırılabilir: veri dizinine ve var olan sertifikaya dokunmaz. Kurulu başka bir
# sürüm varsa kodu değiştirmez (güncelleme için sap-refresh-update).
#
# Ortam değişkenleri (varsayılan):
#   SAP_REFRESH_PREFIX     /opt/sap-refresh        kod: releases/<sürüm>/ ve current bağı
#   SAP_REFRESH_STATE_DIR  /var/lib/sap-refresh    veri: data/ inventory/ tls/ backups/
#   SAP_REFRESH_USER       saprefresh              servis kullanıcısı
#   SAP_REFRESH_BIN_DIR    /usr/local/bin          sap-refresh ve sap-refresh-update
#   SAP_REFRESH_CONF_DIR   /etc/sap-refresh        sap-refresh.conf
#   SAP_REFRESH_UNIT_DIR   /etc/systemd/system     sap-refresh.service
#   SAP_REFRESH_PORT       8443
#   SAP_REFRESH_RFCSDK     /usr/local/sap/nwrfcsdk SAP NW RFC SDK (--rfcsdk ile de verilir)
#
# --root <dizin>: tüm yollar bu dizinin altına kurulur (sınama için; root gerekmez).
# --no-systemd: birim dosyası yazılır ama systemctl çağrılmaz. --no-user: kullanıcı açılmaz,
# sahiplik değiştirilmez, sarmalayıcı kullanıcı değiştirmez ve servis root çalışır (uyarı).
# --helpers-only: yalnızca sarmalayıcı, güncelleyici, yapılandırma ve birimler bu paketten yazılır
# (+ daemon-reload, sap-refresh-updater.path etkinleştirilir); sap-refresh-update kullanır (eski
# sürümün güncelleyicisi de: yükseltmede arayüzden güncelleme birimleri kendiliğinden kurulur).
# Kurulum yapılmış olmalı.
# --web-update / --no-web-update: arayüzden güncelleme (VARSAYILAN KAPALI). Verilmezse conf'taki
# tercih korunur (güncelleme ve geri dönüş dahil), yoksa kapalı. Açıkken (yalnızca systemd'li
# kurulumda) sap-refresh-updater.path/.service (root) kurulur ve etkinleşir, conf'a
# SAP_REFRESH_WEB_UPDATE=1 yazılır. Kapalıyken birimler durdurulup kaldırılır, işaret 0 olur ve
# bekleyen istek/paket silinir. Risk: web süreci ele geçirilirse root olunabilir.
# --rfcsdk <yol>: SAP NW RFC SDK dizini (<yol>/lib/libsapnwrfc.so). Verilmezse sırasıyla
# SAP_REFRESH_RFCSDK, var olan sap-refresh.conf ve /usr/local/sap/nwrfcsdk denenir. Bulunursa
# birime Environment=SAPNWRFC_HOME=<yol> yazılır; bulunmazsa uyarı verilir ve kuruluma devam
# edilir (SDK'yı kullanan adım henüz yok). İstenen yol her durumda conf'a (SAP_REFRESH_RFCSDK)
# yazılır: sonraki kurulum ve güncelleme aynı yola bakar.
# Yeniden kurulumda birim değiştiyse ve servis çalışıyorsa, süren adım yoksa servis yeniden
# başlatılır; süren adım varsa başlatılmaz, uyarı verilir.
# Kod ve veri dizinlerine işaret dosyası yazılır (.sap-refresh-install, .sap-refresh-state);
# boş olmayan ve işaretsiz bir dizine kurulmaz.
set -euo pipefail
umask 022

die() { echo "Hata: $*" >&2; exit 1; }
# hostname komutu en küçük kurulumlarda bulunmayabilir.
machine_name() {
  local h
  h=$(hostname -f 2>/dev/null || true)
  [[ -n $h ]] || h=$(hostname 2>/dev/null || true)
  [[ -n $h ]] || h=$(uname -n 2>/dev/null || true)
  [[ -n $h ]] || h=localhost
  printf '%s\n' "$h"
}

note() { echo "==> $*"; }
warn() { echo "Uyarı: $*" >&2; }

# valid_path <ad> <değer> [silinebilir]: mutlak, düz ve özel karaktersiz yol; silinebilir
# yollarda sistem dizinleri ve tek bileşenli yollar da reddedilir.
valid_path() {
  local name=$1 v=$2
  [[ $v == /* ]] || die "$name mutlak yol olmalı: $v"
  [[ $v != *[\$\`\'\"\\\#\&%[:space:]]* ]] \
    || die "$name içinde \$, ters tırnak, tırnak, %, boşluk ya da yeni satır olamaz: $v"
  [[ $v == / || ( $v != *//* && $v != */ && /$v/ != */./* && /$v/ != */../* ) ]] \
    || die "$name düz bir yol olmalı (., .., // ya da sonda / olmaz): $v"
  if [[ ${3:-} == silinebilir ]]; then
    case $v in /|/usr|/var|/opt|/etc|/home|/root) die "$name sistem dizini olamaz: $v" ;; esac
    [[ ${v#/} == */* ]] || die "$name tek bileşenli olamaz: $v"
  fi
}

# claim_dir <dizin> <işaret adı> <eski kurulum alt yolu...>: dizin bizim mi? İşaret varsa evet;
# yoksa, boşsa ya da eski (işaretsiz) bir sap-refresh kurulumunun yapısını taşıyorsa işaret
# yazılır; aksi halde kurulmaz.
claim_dir() {
  local dir=$1 marker=$2 p legacy=1
  shift 2
  if [[ -f $dir/$marker && ! -L $dir/$marker ]]; then return 0; fi
  if [[ -e $dir && -n $(ls -A "$dir" 2>/dev/null) ]]; then
    for p in "$@"; do [[ -e $dir/$p || -L $dir/$p ]] || legacy=0; done
    ((legacy)) || die "$dir boş değil ve sap-refresh kurulumu değil ($marker yok); başka bir dizin seçin"
  fi
  mkdir -p "$dir"
  echo "sap-refresh kurulumu; uninstall.sh bu dosyayı arar" > "$dir/$marker"
  chmod 644 "$dir/$marker"
}

ROOT=""
SYSTEMD=1
MKUSER=1
HELPERS_ONLY=0
WEB_ARG=""
RFCSDK_ARG=""
while (($#)); do
  case $1 in
    --root) [[ $# -ge 2 ]] || die "--root bir dizin ister"; ROOT=$2; shift 2 ;;
    --root=*) ROOT=${1#--root=}; shift ;;
    --no-systemd) SYSTEMD=0; shift ;;
    --no-user) MKUSER=0; shift ;;
    --helpers-only) HELPERS_ONLY=1; shift ;;
    --web-update) WEB_ARG=1; shift ;;
    --no-web-update) WEB_ARG=0; shift ;;
    --rfcsdk) [[ $# -ge 2 && -n $2 ]] || die "--rfcsdk bir dizin ister"; RFCSDK_ARG=$2; shift 2 ;;
    --rfcsdk=*) RFCSDK_ARG=${1#--rfcsdk=}; [[ -n $RFCSDK_ARG ]] || die "--rfcsdk bir dizin ister"; shift ;;
    -h|--help) sed -n '2,40p' "$0"; exit 0 ;;
    *) die "bilinmeyen seçenek: $1" ;;
  esac
done

[[ $(uname -m) == x86_64 ]] || die "bu paket yalnızca x86_64 içindir (bu makine: $(uname -m))"
if [[ -z $ROOT && $(id -u) -ne 0 ]]; then die "root olarak çalıştırın (sınama için: --root <dizin>)"; fi
if [[ -n $ROOT ]]; then
  mkdir -p "$ROOT"
  ROOT=$(cd "$ROOT" && pwd)
fi

PREFIX=${SAP_REFRESH_PREFIX:-/opt/sap-refresh}
STATE=${SAP_REFRESH_STATE_DIR:-/var/lib/sap-refresh}
SVC_USER=${SAP_REFRESH_USER:-saprefresh}
BIN_DIR=${SAP_REFRESH_BIN_DIR:-/usr/local/bin}
CONF_DIR=${SAP_REFRESH_CONF_DIR:-/etc/sap-refresh}
UNIT_DIR=${SAP_REFRESH_UNIT_DIR:-/etc/systemd/system}
PORT=${SAP_REFRESH_PORT:-8443}
if ! [[ $PORT =~ ^[0-9]+$ ]] || ((PORT < 1 || PORT > 65535)); then die "geçersiz port: $PORT"; fi
for v in PREFIX STATE CONF_DIR; do valid_path "$v" "${!v}" silinebilir; done
if [[ $PREFIX == "$STATE" || $STATE == "$PREFIX"/* || $PREFIX == "$STATE"/* ]]; then
  die "kod (PREFIX=$PREFIX) ve veri (STATE=$STATE) dizinleri aynı ya da iç içe olamaz"
fi
for v in BIN_DIR UNIT_DIR; do valid_path "$v" "${!v}"; done
[[ $SVC_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "geçersiz kullanıcı adı: $SVC_USER"

SRC=$(cd "$(dirname "$0")" && pwd)
[[ -f $SRC/VERSION && -x $SRC/python/bin/python3 && -d $SRC/app ]] \
  || die "paket dizini eksik: $SRC (VERSION, python/, app/ olmalı)"
VERSION=$(head -c 128 "$SRC/VERSION" | head -n1)
[[ $VERSION =~ ^[0-9A-Za-z][0-9A-Za-z.+_-]*$ && $VERSION != . && $VERSION != .. ]] \
  || die "geçersiz VERSION (harf ya da rakamla başlar; harf, rakam, . + _ -)"

R_PREFIX=$ROOT$PREFIX
R_STATE=$ROOT$STATE
R_BIN=$ROOT$BIN_DIR
R_CONF=$ROOT$CONF_DIR
R_UNIT=$ROOT$UNIT_DIR
OWNER_USER=""
if ((MKUSER)); then OWNER_USER=$SVC_USER; fi

# --- yapılandırma, sarmalayıcı, güncelleyici, birim ---
# write_helpers <şablon dizini>: atomik (geçici dosya + mv); çalışan sap-refresh-update eski
# düğümü okumaya devam eder.
# svc_group: servis kullanıcısının birincil grubu (var olan kullanıcıda aynı adlı grup
# olmayabilir); kullanıcı yoksa (yalnızca --root sınamasında) kullanıcı adı.
svc_group() {
  local g
  [[ -n $OWNER_USER ]] || return 0
  g=$(id -gn "$OWNER_USER" 2>/dev/null || true)
  [[ -n $g ]] || g=$OWNER_USER
  [[ $g =~ ^[A-Za-z_][A-Za-z0-9_.-]{0,31}$ ]] || die "geçersiz grup adı: $g"
  printf '%s\n' "$g"
}

as_owner() {  # servis kullanıcısının yazabildiği dizinde işlem: o kullanıcının yetkisiyle
  if [[ -n $OWNER_USER && $(id -u) -eq 0 ]]; then runuser -u "$OWNER_USER" -- "$@"; else "$@"; fi
}

render() {  # render <şablon> <hedef> <kip>
  local drop=()
  # --no-user: User=/Group= yazılmaz (boş User= ve var olmayan grup birimi bozardı).
  if [[ -z $OWNER_USER ]]; then drop=(-e '/^User=@SVC_USER@$/d' -e '/^Group=@SVC_GROUP@$/d'); fi
  # SDK bulunmadıysa Environment=SAPNWRFC_HOME= satırı yazılmaz.
  if [[ -z $RFCSDK ]]; then drop+=(-e '/^Environment=SAPNWRFC_HOME=@RFCSDK@$/d'); fi
  sed "${drop[@]}" -e "s#@RFCSDK@#${RFCSDK:+$ROOT$RFCSDK}#g" -e "s#@CONF_DIR@#$R_CONF#g" -e "s#@PREFIX@#$R_PREFIX#g" -e "s#@STATE_DIR@#$R_STATE#g" -e "s#@BIN_DIR@#$R_BIN#g" \
      -e "s#@SVC_USER@#$OWNER_USER#g" -e "s#@SVC_GROUP@#$SVC_GROUP#g" -e "s#@PORT@#$PORT#g" \
      "$1" > "$2.tmp"
  chmod "$3" "$2.tmp"
  mv "$2.tmp" "$2"
}
write_helpers() {
  local src=$1
  SVC_GROUP=$(svc_group)
  install -d -m 755 "$R_BIN" "$R_CONF"
  render "$src/sap-refresh" "$R_BIN/sap-refresh" 755
  install -m 755 "$src/sap-refresh-update" "$R_BIN/sap-refresh-update.tmp"
  mv "$R_BIN/sap-refresh-update.tmp" "$R_BIN/sap-refresh-update"
  cat > "$R_CONF/sap-refresh.conf.tmp" <<EOF2
# install.sh tarafından yazıldı; sap-refresh-update ve uninstall.sh okur (sahibi root, 644).
# Ortam değişkeni bu değerleri ezer.
: "\${SAP_REFRESH_PREFIX:=$PREFIX}"
: "\${SAP_REFRESH_STATE_DIR:=$STATE}"
: "\${SAP_REFRESH_USER:=$OWNER_USER}"
: "\${SAP_REFRESH_BIN_DIR:=$BIN_DIR}"
: "\${SAP_REFRESH_UNIT_DIR:=$UNIT_DIR}"
: "\${SAP_REFRESH_PORT:=$PORT}"
: "\${SAP_REFRESH_SYSTEMD:=$CONF_SYSTEMD}"
: "\${SAP_REFRESH_RFCSDK:=$RFCSDK_WANT}"
: "\${SAP_REFRESH_WEB_UPDATE:=$WEB_UPDATE}"
EOF2
  chmod 644 "$R_CONF/sap-refresh.conf.tmp"
  mv "$R_CONF/sap-refresh.conf.tmp" "$R_CONF/sap-refresh.conf"
  note "sarmalayıcı: $R_BIN/sap-refresh, güncelleyici: $R_BIN/sap-refresh-update"

  install -d -m 755 "$R_UNIT"
  render "$src/sap-refresh.service" "$R_UNIT/sap-refresh.service" 644
  if [[ -z $OWNER_USER ]]; then
    warn "--no-user: servis birimi root olarak çalışacak (User=/Group= yok); üretimde servis kullanıcısıyla kurun"
  fi
  # Arayüzden güncelleme: istek dizini (servis kullanıcısının, 700) ve root yetkili birimler.
  # Birimler yalnızca açıkken (WEB_UPDATE=1, systemd'li kurulum) yazılır; kapalıyken durdurulur,
  # kaldırılır ve bekleyen istek/paket silinir (servis kullanıcısının yetkisiyle).
  install -d -m 700 "$R_STATE/data" "$R_STATE/data/updates"
  if [[ -n $OWNER_USER ]]; then chown "$OWNER_USER:" "$R_STATE/data/updates"; fi
  if ((WEB_UPDATE)); then
    render "$src/sap-refresh-updater.path" "$R_UNIT/sap-refresh-updater.path" 644
    render "$src/sap-refresh-updater.service" "$R_UNIT/sap-refresh-updater.service" 644
  else
    if ((SYSTEMD)) && [[ -f $R_UNIT/sap-refresh-updater.path ]]; then
      systemctl disable --now sap-refresh-updater.path || warn "sap-refresh-updater.path durdurulamadı"
    fi
    rm -f "$R_UNIT/sap-refresh-updater.path" "$R_UNIT/sap-refresh-updater.service"
    as_owner find "$R_STATE/data/updates" -mindepth 1 -maxdepth 1 \( -name request.json -o -name '*.tar.gz' \
      -o -name '.upload-*' -o -name '.request-*' \) -exec rm -rf -- {} + 2>/dev/null || true
  fi
  if ((SYSTEMD)); then
    systemctl daemon-reload
    note "birim yazıldı ve yeniden yüklendi: $R_UNIT/sap-refresh.service"
    if ((WEB_UPDATE)); then
      systemctl enable --now sap-refresh-updater.path
    fi
  else
    note "systemd atlandı (--no-systemd); birim dosyası: $R_UNIT/sap-refresh.service"
  fi
  if ((WEB_UPDATE)); then
    note "arayüzden güncelleme AÇIK (sap-refresh-updater.path); risk: web süreci ele geçirilirse root olunabilir. Kapatmak için: install.sh --no-web-update"
  else
    note "arayüzden güncelleme kapalı; açmak için: install.sh --web-update (risk: web süreci ele geçirilirse root olunabilir)"
  fi
}

# conf'a yazılacak SAP_REFRESH_SYSTEMD: --helpers-only kipinde var olan değer korunur
# (güncelleyici --no-systemd ile çağrılsa bile kurulumun kipi ezilmez).
CONF_SYSTEMD=$SYSTEMD
if ((HELPERS_ONLY)) && [[ -f $R_CONF/sap-refresh.conf ]]; then
  # shellcheck disable=SC2016  # $ bilerek düz metin
  old=$(sed -n 's/^: "\${SAP_REFRESH_SYSTEMD:=\([01]\)}"$/\1/p' "$R_CONF/sap-refresh.conf" | head -n1)
  CONF_SYSTEMD=${old:-$SYSTEMD}
fi

# Arayüzden güncelleme tercihi: --web-update/--no-web-update, yoksa conf'taki, yoksa kapalı.
WEB_UPDATE=$WEB_ARG
if [[ -z $WEB_UPDATE && -f $R_CONF/sap-refresh.conf ]]; then
  # shellcheck disable=SC2016  # $ bilerek düz metin
  WEB_UPDATE=$(sed -n 's/^: "\${SAP_REFRESH_WEB_UPDATE:=\([01]\)}"$/\1/p' "$R_CONF/sap-refresh.conf" | head -n1)
fi
WEB_UPDATE=${WEB_UPDATE:-0}
if ((WEB_UPDATE && !CONF_SYSTEMD)); then
  warn "arayüzden güncelleme systemd gerektirir (--no-systemd kurulum); kapalı kalıyor"
  WEB_UPDATE=0
fi

# --- SAP NW RFC SDK ---
# Sıra: --rfcsdk, SAP_REFRESH_RFCSDK, var olan conf, varsayılan. Yalnızca dosya varlığına bakılır;
# yüklenebilirlik `sap-refresh rfcsdk` ile denetlenir.
RFCSDK_DEFAULT=/usr/local/sap/nwrfcsdk
RFCSDK_WANT=${RFCSDK_ARG:-${SAP_REFRESH_RFCSDK:-}}
if [[ -z $RFCSDK_WANT && -f $R_CONF/sap-refresh.conf ]]; then
  # shellcheck disable=SC2016  # $ bilerek düz metin
  RFCSDK_WANT=$(sed -n 's/^: "\${SAP_REFRESH_RFCSDK:=\(.*\)}"$/\1/p' "$R_CONF/sap-refresh.conf" | head -n1)
fi
RFCSDK_WANT=${RFCSDK_WANT:-$RFCSDK_DEFAULT}
valid_path "RFC SDK yolu" "$RFCSDK_WANT"
RFCSDK=""
if [[ -f $ROOT$RFCSDK_WANT/lib/libsapnwrfc.so ]]; then
  RFCSDK=$RFCSDK_WANT
  note "RFC SDK bulundu: $RFCSDK (birime SAPNWRFC_HOME yazılır)"
else
  warn "RFC SDK bulunamadı: $RFCSDK_WANT/lib/libsapnwrfc.so yok. Kurulum sürüyor; SDK'yı açtıktan sonra install.sh --rfcsdk <yol> ile yeniden çalıştırın (durum: sap-refresh rfcsdk)"
fi

if ((HELPERS_ONLY)); then
  [[ -L $R_PREFIX/current && -d $R_PREFIX/releases ]] || die "kurulum bulunamadı: $R_PREFIX (önce install.sh)"
  claim_dir "$R_PREFIX" .sap-refresh-install releases current
  claim_dir "$R_STATE" .sap-refresh-state data tls
  note "yalnızca yardımcılar yazılıyor ($VERSION)"
  write_helpers "$SRC"
  exit 0
fi

note "sap-refresh $VERSION kuruluyor${ROOT:+ (kök: $ROOT)}"

# --- servis kullanıcısı ---
if ((MKUSER)); then
  if id -u "$SVC_USER" >/dev/null 2>&1; then
    note "kullanıcı var: $SVC_USER"
  else
    nologin=/sbin/nologin
    [[ -x $nologin ]] || nologin=/usr/sbin/nologin
    useradd --system --user-group --no-create-home --home-dir "$STATE" --shell "$nologin" \
      --comment "sap-refresh servisi" "$SVC_USER"
    note "kullanıcı açıldı: $SVC_USER"
  fi
fi
own() { if ((MKUSER)); then chown "$SVC_USER:" "$@"; fi; }

# RFC SDK: root'un [[ -f ]] denetimi geçse de servis kullanıcısı üst klasöre giremeyebilir.
# Kütüphaneyi servis kullanıcısı olarak okumayı dener; okuyamıyorsa uyarır (kurulum sürer).
# --no-user (servis root) ve --root (sınama) kiplerinde atlanır.
if [[ -n $RFCSDK && -n $OWNER_USER && -z $ROOT && $(id -u) -eq 0 ]]; then
  if ! runuser -u "$OWNER_USER" -- test -r "$RFCSDK/lib/libsapnwrfc.so" 2>/dev/null; then
    warn "SDK klasörüne erişilemiyor (izin): $RFCSDK. Servis kullanıcısının okuyabilmesi için: chmod a+rX $(dirname "$RFCSDK") && chmod -R a+rX $RFCSDK"
  fi
fi

# --- kod ---
claim_dir "$R_PREFIX" .sap-refresh-install releases current
claim_dir "$R_STATE" .sap-refresh-state data tls
mkdir -p "$R_PREFIX/releases"
REL="$R_PREFIX/releases/$VERSION"
current=""
if [[ -L $R_PREFIX/current ]]; then current=$(basename "$(readlink "$R_PREFIX/current")"); fi
if [[ -n $current && $current != "$VERSION" ]]; then
  note "kurulu sürüm $current; kod değiştirilmedi. Güncellemek için: sap-refresh-update <paket.tar.gz>"
else
  if [[ ! -d $REL ]]; then
    tmp="$R_PREFIX/releases/.kurulum-$$"
    rm -rf "$tmp"
    mkdir "$tmp"
    # -a değil: SELinux etiketi kaynaktan (ör. admin_home_t) taşınmasın, hedefinkini alsın.
    cp -R --preserve=mode,timestamps,links "$SRC/." "$tmp/"
    find "$tmp" -name __pycache__ -prune -exec rm -rf {} +
    mv -T "$tmp" "$REL"
    if [[ -z $ROOT ]] && command -v restorecon >/dev/null; then restorecon -R "$REL" || true; fi
    note "kod: $REL"
  else
    note "kod zaten var: $REL"
  fi
  if [[ -z $current ]]; then
    ln -sfn "releases/$VERSION" "$R_PREFIX/current.tmp"
    mv -T "$R_PREFIX/current.tmp" "$R_PREFIX/current"
    note "current -> releases/$VERSION"
  fi
fi
APP="$R_PREFIX/current"

# --- veri dizini ---
first_inventory=0
[[ -d $R_STATE/inventory ]] || first_inventory=1
for d in "" data inventory tls backups; do
  install -d -m 700 "$R_STATE/$d"
  own "$R_STATE/$d"
done
if ((first_inventory)) && [[ ! -e $R_STATE/inventory/ORNEK.yaml ]]; then
  install -m 600 "$APP/inventory/ORNEK.yaml" "$R_STATE/inventory/ORNEK.yaml"
  own "$R_STATE/inventory/ORNEK.yaml"
  note "envanter örneği: $R_STATE/inventory/ORNEK.yaml"
fi

# --- TLS ---
CERT="$R_STATE/tls/cert.pem"
KEY="$R_STATE/tls/key.pem"
if [[ -e $CERT ]]; then
  note "sertifika var, dokunulmadı: $CERT"
else
  [[ ! -e $KEY ]] || die "$KEY var ama $CERT yok; anahtarı taşıyın ya da sertifikayı koyun"
  command -v openssl >/dev/null || die "openssl bulunamadı: 'dnf install openssl' ile kurun ya da $CERT ve $KEY dosyalarını kendiniz koyun"
  host=$(machine_name)
  host=${host:0:64}
  [[ $host =~ ^[A-Za-z0-9.-]+$ ]] || die "makine adı sertifika için uygun değil: $host"
  cnf=$(mktemp)
  cat > "$cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $host
[ext]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
subjectAltName = DNS:$host, IP:127.0.0.1
EOF
  ( umask 077
    openssl req -x509 -new -newkey rsa:3072 -nodes -sha256 -days 825 -config "$cnf" \
      -keyout "$KEY.tmp" -out "$CERT.tmp" 2>/dev/null ) || { rm -f "$cnf" "$KEY.tmp" "$CERT.tmp"; die "openssl sertifika üretemedi"; }
  rm -f "$cnf"
  chmod 600 "$KEY.tmp"
  chmod 644 "$CERT.tmp"
  own "$KEY.tmp" "$CERT.tmp"
  mv "$KEY.tmp" "$KEY"
  mv "$CERT.tmp" "$CERT"
  note "kendinden imzalı sertifika üretildi (CN=$host, 825 gün): $CERT"
fi

# unit_restart: birim değişti. Süren adım varken (busy çıkışı 0 değil) yeniden başlatılmaz.
unit_restart() {
  local rc=0
  "$R_BIN/sap-refresh" busy >/dev/null 2>&1 || rc=$?
  if ((rc != 0)); then
    local why="çalışan adım var"
    ((rc == 1)) || why="süren adım denetimi başarısız (çıkış $rc)"
    warn "birim değişti ama $why; servis yeniden başlatılmadı. Adım bitince servisi şu komutla yeniden başlatın: systemctl restart sap-refresh"
    return 0
  fi
  if ((SYSTEMD)); then
    systemctl restart sap-refresh.service
    note "birim değişti; servis yeniden başlatıldı"
  else
    note "birim değişti; systemd yok (--no-systemd): servis çalışıyorsa şu komutla yeniden başlatın: systemctl restart sap-refresh"
  fi
}

old_unit=""
if [[ -f $R_UNIT/sap-refresh.service ]]; then old_unit=$(<"$R_UNIT/sap-refresh.service"); fi
write_helpers "$APP"
unit_changed=0
[[ -n $old_unit && $old_unit != "$(<"$R_UNIT/sap-refresh.service")" ]] && unit_changed=1
if ((unit_changed)); then
  # systemd'de yalnızca çalışan servis yeniden başlatılır (çalışmıyorsa enable --now başlatır).
  if ((SYSTEMD == 0)) || systemctl is-active --quiet sap-refresh.service; then unit_restart; fi
fi
if ((SYSTEMD)); then
  systemctl enable --now sap-refresh.service
  note "servis etkin: systemctl status sap-refresh"
fi

# --- ilk kullanıcı ---
users=$("$R_BIN/sap-refresh" user list 2>/dev/null || true)
if [[ -z $users ]]; then
  if [[ -t 0 && -t 1 ]]; then
    read -r -p "Henüz web kullanıcısı yok. Şimdi eklensin mi? Kullanıcı adı (boş: atla): " name
    if [[ -n $name ]]; then "$R_BIN/sap-refresh" user add "$name" || echo "Kullanıcı eklenemedi; sonra: $BIN_DIR/sap-refresh user add <ad>"; fi
  else
    note "henüz web kullanıcısı yok; ekleyin: $BIN_DIR/sap-refresh user add <ad>"
  fi
fi

# --- güvenlik duvarı (yalnızca öneri) ---
if [[ -z $ROOT ]] && command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  note "firewalld açık; port $PORT için (kendiniz çalıştırın):"
  echo "    firewall-cmd --permanent --add-port=$PORT/tcp && firewall-cmd --reload"
fi
note "tamam: https://$(machine_name):$PORT/"
