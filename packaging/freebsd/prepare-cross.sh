#!/bin/sh
# Minimal reviewed FreeBSD cross preparation, run by the pinned freebsd-vm
# action's `prepare:` input. Official README: prepare/run are ALWAYS executed
# with sh in the VM; the working dir and source tree match the host runner.
# Called as: sh packaging/freebsd/prepare-cross.sh <x86_64|aarch64> <version>
# `envs:` on the action carries VERSION / CARGO_INCREMENTAL / CARGO_TERM_COLOR;
# GITHUB_* and CI=true are passed automatically. There is no VM_DIST_DIR,
# MANIFEST, base.txz or sysroot input from the action. Fetch and verify them here.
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

# Use the same quarterly repository for the guest compiler and target std.
# The aarch64 target has no rustup std. Only the amd64 tools run in this VM.
if [ "$ARCH" = aarch64 ]; then
  [ "$(uname -m)" = amd64 ] || { echo "error: expected an amd64 FreeBSD cross builder" >&2; exit 1; }
  mkdir -p /usr/local/etc/pkg/repos
  # ${ABI} must stay LITERAL: FreeBSD's pkg expands it when it reads this
  # config. Escape the dollar inside double quotes so the shell does not
  # expand it under `set -eu` (and shellcheck sees no quoted expression).
  printf "FreeBSD-ports: { url: \"https://pkg.FreeBSD.org/\${ABI}/quarterly\" }\n" \
    > /usr/local/etc/pkg/repos/FreeBSD.conf
  pkg update -f -q
fi

pkg install -y bash git curl pkgconf cmake-core python3 libxkbcommon wayland \
  libX11 libXcursor libXrandr libXi libxcb mesa-libs vulkan-loader gtk3 \
  webkit2-gtk_41 libsoup3 fontconfig freetype2 alsa-lib

pkg install -y rust
# Verify the toolchain exactly where packaging will look for it: the VM's
# execSSH environment has no login shell, so command -v must succeed here.
command -v cargo >/dev/null 2>&1 || { echo "cargo is unavailable in the VM" >&2; exit 1; }
command -v rustc >/dev/null 2>&1 || { echo "rustc is unavailable in the VM" >&2; exit 1; }
cargo --version
rustc --version

# Follow the FreeBSD cross build from craft-common-actions at 88148a57.
# prepare and run share the workspace, but no shell state.
if [ "$ARCH" = aarch64 ]; then
  # Separate pkg database and cache: never install target packages on the host.
  X=$PWD/target/freebsd-cross
  S=$X/sysroot
  mkdir -p "$PWD/target"
  mkdir "$X"
  mkdir "$X/db" "$X/cache" "$S"
  release=$(freebsd-version -u)
  release=$(printf '%s\n' "$release" | sed 's/-p[0-9]*$//')
  [ "$release" = "$RELEASE-RELEASE" ] || { echo "error: unexpected FreeBSD userland $release" >&2; exit 1; }
  osversion=$(uname -U)
  target_pkg() {
    pkg -o "ABI=FreeBSD:${release%%.*}:aarch64" -o "OSVERSION=$osversion" \
      -o "PKG_DBDIR=$X/db" -o "PKG_CACHEDIR=$X/cache" "$@"
  }
  target_pkg update -q
  host=$(pkg query %v rust)
  cross=$(target_pkg rquery %v rust)
  if [ -z "$host" ] || [ "$host" != "$cross" ]; then
    echo "error: lang/rust versions differ: amd64=$host aarch64=$cross" >&2
    exit 1
  fi
  target_pkg fetch -y -q rust
  tar -xf "$X/cache/rust-$cross.pkg" -C "$X" --include "*usr/local/lib/rustlib/$TARGET/*"
  # Keep the target standard library private. Cargo passes this sysroot only to target rustc.
  [ -d "$X/usr/local/lib/rustlib/$TARGET/lib" ] || { echo "error: missing $TARGET rustlib" >&2; exit 1; }

  base="https://download.freebsd.org/releases/arm64/aarch64/$release"
  curl -fL --proto '=https' --proto-redir '=https' --connect-timeout 20 \
    --max-time 600 -o "$X/MANIFEST" "$base/MANIFEST"
  curl -fL --proto '=https' --proto-redir '=https' --connect-timeout 20 \
    --max-time 600 -o "$X/base.txz" "$base/base.txz"
  want=$(awk '$1 == "base.txz" { print $2 }' "$X/MANIFEST")
  [ -n "$want" ] || { echo "MANIFEST has no base.txz digest" >&2; exit 1; }
  got=$(sha256 -q "$X/base.txz")
  [ "$want" = "$got" ] || { echo "error: base.txz does not match its MANIFEST" >&2; exit 1; }
  tar -xf "$X/base.txz" -C "$S" ./lib ./usr/lib ./usr/include ./usr/libdata ./usr/share

  # xorgproto supplies the .pc files needed by GTK but absent from its runtime dependencies.
  target_pkg fetch -y -q -d libxkbcommon wayland libX11 libXcursor libXrandr libXi libxcb \
    mesa-libs vulkan-loader gtk3 webkit2-gtk_41 libsoup3 fontconfig freetype2 alsa-lib xorgproto
  for archive in "$X"/cache/*.pkg; do
    # pkg's name-version.pkg entries can be symlinks to hashed cache files.
    case "$archive" in */rust-*) continue ;; esac
    tar -xf "$archive" -C "$S" --exclude '+*'
  done
  [ -f "$S/usr/local/libdata/pkgconfig/gdk-3.0.pc" ] || { echo "error: missing target gdk-3.0.pc" >&2; exit 1; }

  # Compile-only calls must not see linker flags. Put the versioned triple last:
  # cc-rs may pass its own unversioned --target to clang.
  for tool in cc c++; do
    cat > "$X/$tool" <<EOF
#!/bin/sh
exec $tool --sysroot="$S" -I"$S/usr/local/include" "\$@" --target=$TARGET$RELEASE
EOF
    chmod +x "$X/$tool"
  done
  cat > "$X/aarch64-cc" <<EOF
#!/bin/sh
exec "$X/cc" -fuse-ld=lld -L"$S/usr/local/lib" -Wl,-rpath-link,"$S/usr/local/lib" "\$@"
EOF
  chmod +x "$X/aarch64-cc"
fi

echo "FreeBSD $RELEASE preparation complete for $TARGET"
