#!/bin/sh
# Minimal reviewed FreeBSD cross preparation, run by the pinned freebsd-vm
# action's `prepare:` input. Official README: prepare/run are ALWAYS executed
# with sh in the VM; the working dir and source tree match the host runner.
# Called as: sh packaging/freebsd/prepare-cross.sh <x86_64|aarch64> <version>
# `envs:` on the action carries VERSION / CARGO_INCREMENTAL / CARGO_TERM_COLOR;
# GITHUB_* and CI=true are passed automatically. There is no VM_DIST_DIR,
# MANIFEST, base.txz or sysroot input from the action, so none is used here.
set -eu

ARCH="${1:-}"
RELEASE="${2:-15.1}"
if [ "$ARCH" = x86_64 ]; then
  TARGET=x86_64-unknown-freebsd
elif [ "$ARCH" = aarch64 ]; then
  TARGET=aarch64-unknown-freebsd
else
  echo "usage: $0 <x86_64|aarch64> [freebsd-version]" >&2
  exit 2
fi
case "$RELEASE" in
  *[!0-9.]*|'') echo "unreviewed FreeBSD release: $RELEASE" >&2; exit 2 ;;
esac

# FreeBSD's own sh + sha256 (sha256sum is a GNU coreutils name, not base).
[ "$(uname -s)" = FreeBSD ] || { echo "prepare must run inside the FreeBSD VM" >&2; exit 1; }
command -v sha256 >/dev/null 2>&1 || { echo "sha256 is unavailable" >&2; exit 1; }

# Cap ZFS ARC as the reviewed upstream prepare does, to avoid ThinLTO OOM.
if sysctl -n vfs.zfs.arc_max >/dev/null 2>&1; then
  sysctl vfs.zfs.arc_max=2147483648 || echo "::warning::could not cap the ZFS ARC"
fi

pkg install -y bash git curl pkgconf cmake-core python3 libxkbcommon wayland \
  libX11 libXcursor libXrandr libXi libxcb mesa-libs vulkan-loader gtk3 \
  webkit2-gtk_41 libsoup3 fontconfig freetype2 alsa-lib

# aarch64-unknown-freebsd is a Rust tier-3 target: rustup publishes no std for
# it, so use FreeBSD's lang/rust package instead for the cross compiler.
if [ "$ARCH" = aarch64 ]; then
  mkdir -p /usr/local/etc/pkg/repos
  # ${ABI} must stay LITERAL: FreeBSD's pkg expands it when it reads this
  # config. Escape the dollar inside double quotes so the shell does not
  # expand it under `set -eu` (and shellcheck sees no quoted expression).
  printf "FreeBSD-ports: { url: \"https://pkg.FreeBSD.org/\${ABI}/quarterly\" }\n" \
    > /usr/local/etc/pkg/repos/FreeBSD.conf
  pkg update -f -q
  pkg install -y rust
else
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- \
    -y --profile minimal --default-toolchain stable
fi

# Verify the base system archive against its own MANIFEST using FreeBSD tools.
# The reviewed upstream flow takes the digest from the official MANIFEST and
# compares it with `sha256 -q`; no externally supplied digest is trusted here.
if [ "$ARCH" = aarch64 ]; then
  X=/var/tmp/craft-cross
  mkdir -p "$X"
  release=$(freebsd-version -u | sed 's/-p[0-9]*$//')
  base="https://download.freebsd.org/releases/arm64/aarch64/$release"
  curl -fL --proto '=https' --proto-redir '=https' --connect-timeout 20 \
    --max-time 600 -o "$X/MANIFEST" "$base/MANIFEST"
  curl -fL --proto '=https' --proto-redir '=https' --connect-timeout 20 \
    --max-time 600 -o "$X/base.txz" "$base/base.txz"
  want=$(awk '$1 == "base.txz" { print $2 }' "$X/MANIFEST")
  [ -n "$want" ] || { echo "MANIFEST has no base.txz digest" >&2; exit 1; }
  got=$(sha256 -q "$X/base.txz")
  [ "$want" = "$got" ] || { echo "error: base.txz does not match its MANIFEST" >&2; exit 1; }
fi

echo "FreeBSD $RELEASE preparation complete for $TARGET"
