#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root/immortalwrt"
state="$root/x86-full-packages.tar.zst"

case "${1:?Specify configure, packages or image}" in
  configure)
    patch --batch -p1 -d feeds/packages -i "$root/patches/guest-shutdown-alternatives.patch"
    git -C feeds/packages diff -- utils/qemu/Makefile utils/qemu/files/shutdown utils/open-vm-tools/Makefile >> source-patches.diff
    driver=CONFIG_PACKAGE_kmod-usb-net-rtl8152-vendor
    sed -i -e "/^${driver}=/d" -e "/^# ${driver} is not set$/d" .config
    cat "$root/profiles/x86-full-conflicts.config" >> .config
    cat "$root/profiles/x86-full-conflicts.config" >> requested.config
    make defconfig
    python3 "$root/check-config.py" requested.config .config
    ;;
  packages)
    node_stamps=(build_dir/target-*/node-v*/.built)
    if (( ${#node_stamps[@]} != 1 )); then
      echo "The pinned Node.js cache must contain exactly one completed target build." >&2
      exit 1
    fi
    node_dir="$(dirname "${node_stamps[0]}")"
    test -x "$node_dir/ipkg-install/usr/bin/node"
    # OpenWrt's normal preparation hash includes source mtimes. A fresh checkout
    # changes them even for identical input, so retain the stamp from this exact cache key.
    touch "$node_dir/.no_autorebuild"
    original="$(stat -c %y "$node_dir/.built")"
    timeout 15m make -j"${JOBS:-4}" package/feeds/packages/node/compile BUILD_LOG=1
    test "$(stat -c %y "$node_dir/.built")" = "$original"
    echo "Restored Node.js was packaged without recompiling it."

    make download -j8
    staging="$(make --no-print-directory -s val.STAGING_DIR)"
    [[ "$staging" == "$PWD"/staging_dir/target-* ]]
    make -j"${JOBS:-4}" "$staging/stamp/.package_compile" BUILD_LOG=1
    test "$(stat -c %y "$node_dir/.built")" = "$original"
    echo "Full package compilation reused the restored Node.js binary."
    df -h .
    kernels=(build_dir/target-*/linux-x86_64)
    (( ${#kernels[@]} == 1 ))
    test -s "$staging/base-files.version"
    test -s "$staging/kernel.version"
    # Store the installer inputs and kernel, rather than every package's objects.
    # Build signing keys are generated afresh by the image step.
    tar --exclude=private-key.pem --exclude=key-build --exclude=signing_key.pem \
      -I 'zstd -1 -T2' -cf "$state" bin staging_dir tmp "${kernels[0]}"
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
