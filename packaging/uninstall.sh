#!/bin/bash
# sap-refresh kaldırma (root). Varsayılan olarak veri dizini (veritabanları, envanter,
# sertifika, yedekler) ve servis kullanıcısı korunur; --purge ikisini de siler.
#
#   uninstall.sh [--purge] [--root <dizin>] [--no-systemd] [--no-user]
set -euo pipefail

die() { echo "Hata: $*" >&2; exit 1; }
note() { echo "==> $*"; }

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
# shellcheck source=/dev/null
if [[ -f $ROOT$CONF_DIR/sap-refresh.conf ]]; then . "$ROOT$CONF_DIR/sap-refresh.conf"; fi
PREFIX=${SAP_REFRESH_PREFIX:-/opt/sap-refresh}
STATE=${SAP_REFRESH_STATE_DIR:-/var/lib/sap-refresh}
SVC_USER=${SAP_REFRESH_USER-saprefresh}
BIN_DIR=${SAP_REFRESH_BIN_DIR:-/usr/local/bin}
UNIT_DIR=${SAP_REFRESH_UNIT_DIR:-/etc/systemd/system}
if [[ ${SAP_REFRESH_SYSTEMD:-1} == 0 ]]; then SYSTEMD=0; fi

if ((SYSTEMD)) && [[ -f $ROOT$UNIT_DIR/sap-refresh.service ]]; then
  systemctl disable --now sap-refresh.service || true
fi
rm -f "$ROOT$UNIT_DIR/sap-refresh.service"
if ((SYSTEMD)); then systemctl daemon-reload || true; fi
rm -f "$ROOT$BIN_DIR/sap-refresh" "$ROOT$BIN_DIR/sap-refresh-update"
rm -rf "${ROOT}${PREFIX:?}" "${ROOT}${CONF_DIR:?}"
note "kod, komutlar ve servis kaldırıldı"

if ((PURGE)); then
  rm -rf "${ROOT}${STATE:?}"
  if ((MKUSER)) && [[ -n $SVC_USER ]] && id -u "$SVC_USER" >/dev/null 2>&1; then
    userdel "$SVC_USER" || true
  fi
  note "veri dizini ve kullanıcı silindi: $ROOT$STATE"
else
  note "veri korundu: $ROOT$STATE (silmek için --purge)"
fi
