#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root/immortalwrt"
state="$root/x86-full-packages.tar.zst"

verify_rust_toolchain() {
  local host="$1" target_std
  "$host/bin/rustc" --version
  "$host/bin/cargo" --version
  target_std="$("$host/bin/rustc" --print target-libdir --target x86_64-unknown-linux-musl)"
  compgen -G "$target_std/libstd-*.rlib" >/dev/null
}

case "${1:?Specify configure, rust, packages or image}" in
  configure)
    patch --batch -p1 -d feeds/packages -i "$root/patches/guest-shutdown-alternatives.patch"
    git -C feeds/packages add -N utils/qemu/files/shutdown
    git -C feeds/packages diff -- utils/qemu/Makefile utils/qemu/files/shutdown utils/open-vm-tools/Makefile >> source-patches.diff
    driver=CONFIG_PACKAGE_kmod-usb-net-rtl8152-vendor
    sed -i -e "/^${driver}=/d" -e "/^# ${driver} is not set$/d" .config
    cat "$root/profiles/x86-full-conflicts.config" >> .config
    cat "$root/profiles/x86-full-conflicts.config" >> requested.config
    make defconfig
    python3 "$root/check-config.py" requested.config .config
    ;;
  rust)
    make -j"${JOBS:-4}" package/feeds/packages/rust/host/compile BUILD_LOG=1
    staging="$(make --no-print-directory -s val.STAGING_DIR)"
    [[ "$staging" == "$PWD"/staging_dir/target-* ]]
    verify_rust_toolchain "$staging/host"
    tar -I 'zstd -1 -T2' -cf "$root/x86-full-rust.tar.zst" -C "$PWD" "${staging#"$PWD/"}/host"
    ;;
  packages)
    tar -I zstd -xf "$root/x86-full-rust.tar.zst"
    staging="$(make --no-print-directory -s val.STAGING_DIR)"
    [[ "$staging" == "$PWD"/staging_dir/target-* ]]
    verify_rust_toolchain "$staging/host"
    sed -i -e '/^\$(eval \$(call HostBuild))$/i include $(TOPDIR)/../patches/rust-cached-install.mk' feeds/packages/lang/rust/Makefile
    git -C feeds/packages diff -- lang/rust/Makefile utils/qemu/Makefile utils/qemu/files/shutdown utils/open-vm-tools/Makefile > source-patches.diff

    node_stamps=(build_dir/target-*/node-v*/.built)
    if (( ${#node_stamps[@]} != 1 )); then
      echo "The pinned Node.js cache must contain exactly one completed target build." >&2
      exit 1
    fi
    node_dir="$(dirname "${node_stamps[0]}")"
    test -x "$node_dir/ipkg-install/usr/bin/node"
    saved=".xzt8wrt-node/${node_dir##*/}"
    mkdir -p "$saved"
    cp -a "$node_dir/ipkg-install/." "$saved/"
    original="$(sha256sum "$saved/usr/bin/node")"
    original="${original%% *}"
    node_recipe=feeds/packages/lang/node/node/Makefile
    python3 - "$node_recipe" "$root/patches/node-cached-install.mk" <<'PY_NODE'
from pathlib import Path
import sys

recipe, fragment = map(Path, sys.argv[1:])
text = recipe.read_text()
target = '$(eval $(call BuildPackage,node))'
if text.count(target) != 1:
    raise SystemExit('Cannot locate the pinned OpenWrt Node.js package declaration')
recipe.write_text(text.replace(target, fragment.read_text() + '\n' + target))
PY_NODE
    git -C feeds/packages diff -- lang/node/node/Makefile >> source-patches.diff
    timeout 20m make -j"${JOBS:-4}" package/feeds/packages/node/compile BUILD_LOG=1
    check="$(sha256sum "$node_dir/ipkg-install/usr/bin/node")"
    test "${check%% *}" = "$original"
    echo "Repackaged the cached target Node.js binary (SHA256 $original)."

    make download -j8
    make -j"${JOBS:-4}" "$staging/stamp/.package_compile" BUILD_LOG=1
    check="$(sha256sum "$node_dir/ipkg-install/usr/bin/node")"
    test "${check%% *}" = "$original"
    echo "Full package compilation reused the same Node.js binary."
    df -h .
    kernels=(build_dir/target-*/linux-x86_64)
    (( ${#kernels[@]} == 1 ))
    test -s "$staging/base-files.version"
    test -s "$staging/kernel.version"
    # Store the installer inputs and kernel, rather than every package's objects.
    # Build signing keys are generated afresh by the image step.
    tar --exclude=private-key.pem --exclude=key-build --exclude=signing_key.pem \
      -I 'zstd -1 -T2' -cf "$state" bin staging_dir tmp source-patches.diff "${kernels[0]}"
    ;;
  image)
    if [[ "${XZT_RESTORE_PACKAGE_STATE:-0}" == 1 ]]; then
      tar -I zstd -xf "$state"
    fi
    if grep -qx CONFIG_USE_APK=y .config; then
      make --no-print-directory "$PWD/public-key.pem"
      if grep -qx CONFIG_SIGNED_PACKAGES=y .config; then
        install -D -m 644 public-key.pem files/etc/apk/keys/public-key.pem
      fi
    fi
    # Use the package install target directly. The world target would compile
    # again after restoring state, and its quiet wrapper hides APK diagnostics.
    make -j1 V=s package/install 2>&1 | tee "$root/package-install.log"
    make -j"${JOBS:-4}" V=s target/install
    make -j1 package/index json_overview_image_info checksum
    python3 "$root/build-support.py" collect --platform x86 --source "$PWD" --output "$root/artifacts/x86-full"
    ;;
  *) exit 2 ;;
esac
