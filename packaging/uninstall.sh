#!/bin/bash
# sap-refresh kaldırma (root). Varsayılan olarak veri dizini (veritabanları, envanter,
# sertifika, yedekler) ve servis kullanıcısı korunur; --purge ikisini de siler.
#
#   uninstall.sh [--purge] [--root <dizin>] [--no-systemd] [--no-user]
set -euo pipefail

die() { echo "Hata: $*" >&2; exit 1; }
note() { echo "==> $*"; }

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

# safe_conf <dosya>: kaynak olarak okunmadan önce: bağ değil, sahibi root (--root ile çalıştıran
# kullanıcı da olur), grup ve diğerleri yazamaz.
safe_conf() {
  local f=$1 owner mode
  [[ ! -L $f ]] || die "$f sembolik bağ olamaz"
  read -r owner mode < <(stat -c '%u %a' "$f")
  [[ $owner == 0 || ( -n $ROOT && $owner == "$(id -u)" ) ]] \
    || die "$f sahibi root olmalı (şu an uid $owner); okunmadı"
  (( (8#$mode & 8#022) == 0 )) || die "$f grup ya da diğerleri tarafından yazılabilir ($mode); okunmadı (chmod go-w)"
}


ROOT=""
PURGE=0
SYSTEMD=1
MKUSER=1
while (($#)); do
  case $1 in
    --root) [[ $# -ge 2 ]] || die "--root bir dizin ister"; ROOT=$2; shift 2 ;;
    --root=*) ROOT=${1#--root=}; shift ;;
    --purge) PURGE=1; shift ;;
    --no-systemd) SYSTEMD=0; shift ;;
    --no-user) MKUSER=0; shift ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) die "bilinmeyen seçenek: $1" ;;
  esac
done
if [[ -z $ROOT && $(id -u) -ne 0 ]]; then die "root olarak çalıştırın"; fi
if [[ -n $ROOT ]]; then ROOT=$(cd "$ROOT" && pwd); fi

CONF_DIR=${SAP_REFRESH_CONF_DIR:-/etc/sap-refresh}
valid_path SAP_REFRESH_CONF_DIR "$CONF_DIR" silinebilir
CONF=$ROOT$CONF_DIR/sap-refresh.conf
if [[ -e $CONF || -L $CONF ]]; then
  safe_conf "$CONF"
  # shellcheck source=/dev/null
  . "$CONF"
fi
PREFIX=${SAP_REFRESH_PREFIX:-/opt/sap-refresh}
STATE=${SAP_REFRESH_STATE_DIR:-/var/lib/sap-refresh}
SVC_USER=${SAP_REFRESH_USER-saprefresh}
BIN_DIR=${SAP_REFRESH_BIN_DIR:-/usr/local/bin}
UNIT_DIR=${SAP_REFRESH_UNIT_DIR:-/etc/systemd/system}
if [[ ${SAP_REFRESH_SYSTEMD:-1} == 0 ]]; then SYSTEMD=0; fi
valid_path SAP_REFRESH_PREFIX "$PREFIX" silinebilir
valid_path SAP_REFRESH_STATE_DIR "$STATE" silinebilir
if [[ $PREFIX == "$STATE" || $STATE == "$PREFIX"/* || $PREFIX == "$STATE"/* ]]; then
  die "kod (PREFIX=$PREFIX) ve veri (STATE=$STATE) dizinleri aynı ya da iç içe olamaz; hiçbir şey silinmedi"
fi
valid_path SAP_REFRESH_BIN_DIR "$BIN_DIR"
valid_path SAP_REFRESH_UNIT_DIR "$UNIT_DIR"
[[ $SVC_USER =~ ^([a-z_][a-z0-9_-]{0,31})?$ ]] || die "geçersiz kullanıcı adı: $SVC_USER"

# Silmeden önce: dizinler bu kurulumun mu? (install.sh'nin yazdığı işaret dosyaları)
R_PREFIX=$ROOT$PREFIX
R_STATE=$ROOT$STATE
if [[ -e $R_PREFIX && ! -f $R_PREFIX/.sap-refresh-install ]]; then
  die "$R_PREFIX içinde .sap-refresh-install yok; sap-refresh kurulumu olduğu doğrulanamadı, hiçbir şey silinmedi"
fi
if ((PURGE)) && [[ -e $R_STATE && ! -f $R_STATE/.sap-refresh-state ]]; then
  die "$R_STATE içinde .sap-refresh-state yok; veri dizini olduğu doğrulanamadı, hiçbir şey silinmedi"
fi

if ((SYSTEMD)) && [[ -f $ROOT$UNIT_DIR/sap-refresh-updater.path ]]; then
  systemctl disable --now sap-refresh-updater.path || true
fi
if ((SYSTEMD)) && [[ -f $ROOT$UNIT_DIR/sap-refresh.service ]]; then
  systemctl disable --now sap-refresh.service || true
fi
rm -f "$ROOT$UNIT_DIR/sap-refresh.service" "$ROOT$UNIT_DIR/sap-refresh-updater.path" \
  "$ROOT$UNIT_DIR/sap-refresh-updater.service"
if ((SYSTEMD)); then systemctl daemon-reload || true; fi
rm -f "$ROOT$BIN_DIR/sap-refresh" "$ROOT$BIN_DIR/sap-refresh-update"
rm -rf "${R_PREFIX:?}"
rm -f "$CONF"
rmdir "$ROOT$CONF_DIR" 2>/dev/null || true
note "kod, komutlar ve servis kaldırıldı"

if ((PURGE)); then
  rm -rf "${R_STATE:?}"
  if ((MKUSER)) && [[ -n $SVC_USER ]] && id -u "$SVC_USER" >/dev/null 2>&1; then
    userdel "$SVC_USER" || true
  fi
  note "veri dizini ve kullanıcı silindi: $ROOT$STATE"
else
  note "veri korundu: $ROOT$STATE (silmek için --purge)"
fi
