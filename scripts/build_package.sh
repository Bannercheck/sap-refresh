#!/bin/bash
# Kurulum paketi derler: dist/sap-refresh-<sürüm>-linux-x86_64.tar.gz ve .sha256.
#
#   scripts/build_package.sh
#
# Ortam:
#   SAP_REFRESH_VERSION  temel sürüm (varsayılan: pyproject.toml); sona "+<git kısa özet>" eklenir
#   DIST_DIR             çıktı dizini (varsayılan: <depo>/dist)
#   PYTHON_SERIES        taşınabilir CPython serisi (varsayılan 3.12)
#   MAX_GLIBC            izin verilen en yüksek GLIBC sembol sürümü (varsayılan 2.28, RHEL 8)
#
# Python, uv ile indirilen python-build-standalone dağıtımıdır (glibc >= 2.17). Bağımlılıklar
# venv olmadan doğrudan bu Python'un site-packages'ına, manylinux_2_28 tekerlekleriyle kurulur.
# Paket yeniden konumlandırılabilir: derleme yolu pakette kalırsa derleme başarısız olur.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DIST_DIR=${DIST_DIR:-$ROOT/dist}
PYTHON_SERIES=${PYTHON_SERIES:-3.12}
MAX_GLIBC=${MAX_GLIBC:-2.28}
PLATFORM=x86_64-manylinux_2_28

export PYTHONDONTWRITEBYTECODE=1  # derleme yolunu taşıyan .pyc yazılmasın

die() { echo "Hata: $*" >&2; exit 1; }
command -v uv >/dev/null || die "uv bulunamadı (https://docs.astral.sh/uv/)"

base=${SAP_REFRESH_VERSION:-$(sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/pyproject.toml" | head -n1)}
[[ -n $base ]] || die "sürüm okunamadı"
rev=$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo nogit)
VERSION="$base+$rev"
[[ $VERSION =~ ^[0-9A-Za-z.+_-]+$ ]] || die "geçersiz sürüm: $VERSION"
NAME="sap-refresh-$VERSION"
TARBALL="$NAME-linux-x86_64.tar.gz"

WORK=$(mktemp -d "${TMPDIR:-/tmp}/sap-refresh-build.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/$NAME"
mkdir -p "$STAGE"
echo "Sürüm: $VERSION"

# --- taşınabilir Python ---
uv python install "$PYTHON_SERIES" --install-dir "$WORK/uvpy" --no-bin >/dev/null
src=$(find "$WORK/uvpy" -mindepth 1 -maxdepth 1 -type d -name "cpython-$PYTHON_SERIES.*-linux-x86_64-gnu" | head -n1)
[[ -n $src ]] || die "uv Python kurulumu bulunamadı"
cp -a "$src" "$STAGE/python"
PY="$STAGE/python/bin/python3"
pyver=$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
LIB="$STAGE/python/lib/python$pyver"
rm -f "$LIB/EXTERNALLY-MANAGED"
rm -rf "$LIB/test" "$LIB/idlelib" "$LIB/turtledemo"
# uv, sysconfig verisine kurulum yolunu yazar; varsayılan kurulum yoluyla değiştir.
grep -rlF "$src" "$STAGE/python" | while read -r f; do
  sed -i "s#$src#/opt/sap-refresh/current/python#g" "$f"
done

# --- bağımlılıklar (yalnızca çalışma zamanı) ---
mapfile -t deps < <("$PY" -B - "$ROOT/pyproject.toml" <<'EOF'
import sys, tomllib
for d in tomllib.load(open(sys.argv[1], "rb"))["project"]["dependencies"]:
    print(d)
EOF
)
PYTHONDONTWRITEBYTECODE=1 uv pip install --quiet --python "$PY" --python-platform "$PLATFORM" \
  --only-binary :all: --link-mode copy --no-compile \
  --constraint "$ROOT/packaging/constraints.txt" "${deps[@]}"
# Bağımlılıkların konsol betikleri mutlak shebang taşır ve kullanılmaz: sil.
for f in "$STAGE/python/bin/"*; do
  if [[ -f $f && ! -L $f ]] && grep -qF "$STAGE" "$f"; then rm -f "$f"; fi
done
# Paket kökü (app/) içe aktarılabilsin: site-packages'tan göreli yol (-I ile de çalışır).
echo "../../../.." > "$LIB/site-packages/sap_refresh.pth"

# --- uygulama ---
( cd "$ROOT" && tar --exclude='__pycache__' -cf - app steps ) | tar -xf - -C "$STAGE"
mkdir -p "$STAGE/inventory"
cp "$ROOT/inventory/ORNEK.yaml" "$STAGE/inventory/"
cp "$ROOT/packaging/install.sh" "$ROOT/packaging/uninstall.sh" "$ROOT/packaging/sap-refresh-update" \
   "$ROOT/packaging/sap-refresh" "$ROOT/packaging/sap-refresh.service" \
   "$ROOT/packaging/sap-refresh-updater.path" "$ROOT/packaging/sap-refresh-updater.service" "$STAGE/"
chmod 755 "$STAGE/install.sh" "$STAGE/uninstall.sh" "$STAGE/sap-refresh-update" "$STAGE/sap-refresh"
cp "$ROOT/KURULUM.md" "$STAGE/"
echo "$VERSION" > "$STAGE/VERSION"
find "$STAGE" -name '__pycache__' -path "$STAGE/app/*" -prune -exec rm -rf {} +

# --- denetimler ---
if grep -rlF "$WORK" "$STAGE" >/dev/null; then
  grep -rlF "$WORK" "$STAGE" >&2
  die "pakette derleme yolu kaldı (yukarıdaki dosyalar)"
fi
echo "GLIBC taraması (izin verilen en yüksek: $MAX_GLIBC):"
: > "$WORK/glibc.txt"
while IFS= read -r -d '' f; do
  [[ $(head -c 4 "$f" 2>/dev/null | od -An -tx1 | tr -d ' ') == 7f454c46 ]] || continue
  v=$(objdump -T "$f" 2>/dev/null | grep -o 'GLIBC_[0-9][0-9.]*' | sed 's/GLIBC_//' | sort -V | tail -n1 || true)
  echo "${v:-yok} ${f#"$STAGE/"}" >> "$WORK/glibc.txt"
done < <(find "$STAGE" -type f \( -name '*.so' -o -name '*.so.*' -o -perm -u+x \) -print0)
top=$(awk '$1 != "yok" {print $1}' "$WORK/glibc.txt" | sort -V | tail -n1)
echo "  ELF dosyası: $(wc -l < "$WORK/glibc.txt"), en yüksek GLIBC: $top"
echo "  en yüksek isteyenler:"
sort -V -k1,1 "$WORK/glibc.txt" | grep -v '^yok ' | tail -n5 | sed 's/^/    /'
if [[ $(printf '%s\n%s\n' "$top" "$MAX_GLIBC" | sort -V | tail -n1) != "$MAX_GLIBC" ]]; then
  awk -v m="$MAX_GLIBC" '$1 != "yok"' "$WORK/glibc.txt" | sort -V -k1,1 | tail -n5 >&2
  die "GLIBC_$top > $MAX_GLIBC"
fi

# --- arşiv ---
mkdir -p "$DIST_DIR"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || date +%s)" \
  -C "$WORK" -czf "$DIST_DIR/$TARBALL" "$NAME"
( cd "$DIST_DIR" && sha256sum "$TARBALL" > "$TARBALL.sha256" )

# --- öz denetim: temiz ortamda, başka bir dizinde aç ve çalıştır ---
CHECK="$WORK/check"
mkdir -p "$CHECK"
tar -xzf "$DIST_DIR/$TARBALL" -C "$CHECK"
got=$(cd / && env -i "$CHECK/$NAME/python/bin/python3" -I -m app.cli version)
[[ $got == "$VERSION" ]] || die "öz denetim: sürüm '$got', beklenen '$VERSION'"
( cd / && env -i "$CHECK/$NAME/python/bin/python3" -I -c \
    'import yaml, asyncssh, fastapi, uvicorn, jinja2, multipart, app.web.main' ) \
  || die "öz denetim: içe aktarma başarısız"
echo "Öz denetim: tamam (env -i python3 -m app.cli version -> $got)"
echo "Paket: $DIST_DIR/$TARBALL ($(du -h "$DIST_DIR/$TARBALL" | cut -f1))"
cat "$DIST_DIR/$TARBALL.sha256"
