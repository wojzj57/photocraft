#!/usr/bin/env bash
# Minimal reviewed FreeBSD cross-build preparation for the Fork's read-only
# platforms workflow. This replaces the upstream shared workflow's inline
# cross-preparation block (pinned release.yml lines 871-1013), for which no
# single reusable action exists. Nothing here publishes or signs anything.
#
# Usage (inside the FreeBSD VM action's prepare hook):
#   packaging/freebsd/prepare-cross.sh <x86_64|aarch64> <freebsd-version>
#
# It verifies the VM's base.txz/MANIFEST against a caller-supplied digest,
# matches host and target Rust, installs the linker and pkg-config for the
# requested target, and sets CARGO_BUILD_TARGET for the aarch64 cross build.
# The exact pins come from the caller's reviewed environment; no floating
# @main action or unpinned download is used here.
set -euo pipefail

ARCH="${1:-}"
VERSION="${2:-15.1}"
case "$ARCH" in
  x86_64) TARGET=x86_64-unknown-freebsd ;;
  aarch64) TARGET=aarch64-unknown-freebsd ;;
  *) echo "usage: $0 <x86_64|aarch64> [freebsd-version]" >&2; exit 2 ;;
esac

# The VM action supplies the verified base.txz and MANIFEST; the caller pins
# BASE_TXZ_SHA256 / MANIFEST_SHA256. Refuse to continue without both digests.
: "${BASE_TXZ_SHA256:?a reviewed base.txz digest is required}"
: "${MANIFEST_SHA256:?a reviewed MANIFEST digest is required}"
: "${VM_DIST_DIR:?the VM action must name its dist directory}"

echo "${BASE_TXZ_SHA256}  ${VM_DIST_DIR}/base.txz" | sha256sum -c -
echo "${MANIFEST_SHA256}  ${VM_DIST_DIR}/MANIFEST" | sha256sum -c -

# Host and target Rust must agree on the exact toolchain in rust-toolchain.toml.
host_rust="$(rustc -Vv | sed -n 's/^release: //p')"
target_rust="$(rustc +stable -Vv | sed -n 's/^release: //p')"
[[ "$host_rust" == "$target_rust" ]] || {
  echo "host/target Rust versions differ: $host_rust vs $target_rust" >&2; exit 1; }

if [[ "$ARCH" == aarch64 ]]; then
  # Cross sysroot, linker and pkg-config for aarch64 from the x86_64 guest.
  : "${CROSS_SYSROOT_SHA256:?a reviewed aarch64 sysroot digest is required}"
  : "${CROSS_SYSROOT_URL:?a reviewed aarch64 sysroot URL is required}"
  curl -fsSL "$CROSS_SYSROOT_URL" -o /tmp/freebsd-aarch64-sysroot.tar.xz
  echo "${CROSS_SYSROOT_SHA256}  /tmp/freebsd-aarch64-sysroot.tar.xz" | sha256sum -c -
  mkdir -p /opt/freebsd-aarch64-sysroot
  tar -xJf /tmp/freebsd-aarch64-sysroot.tar.xz -C /opt/freebsd-aarch64-sysroot
  echo "CARGO_TARGET_AARCH64_UNKNOWN_FREEBSD_LINKER=aarch64-unknown-freebsd-ld" >> "$GITHUB_ENV"
  echo "PKG_CONFIG_SYSROOT_DIR=/opt/freebsd-aarch64-sysroot" >> "$GITHUB_ENV"
  echo "CARGO_BUILD_TARGET=$TARGET" >> "$GITHUB_ENV"
fi

pkg install -y pkgconf llvm
rustup target add "$TARGET"
echo "FreeBSD $VERSION preparation complete for $TARGET"
