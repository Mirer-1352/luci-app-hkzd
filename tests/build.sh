#!/usr/bin/env bash
# Usage: tests/build.sh 24.10 or tests/build.sh 25.12 on a Linux x86_64 SDK host.
set -euo pipefail
cd "$(dirname "$0")/.."
repo=$PWD
case "$1" in
	24.10)
		version=24.10.8
		gcc=13.3.0
		ext=ipk
		sdk_sha=ac4a0405d2eea821b06f93c14ba13ffa90ad0457648903df7dde02570027ab21
		image_sha=23872c64fdb66d0765e0d17f71453a66e7a91e9ecb10606d5f738e6d166e14ae
		;;
	25.12)
		version=25.12.6
		gcc=14.3.0
		ext=apk
		sdk_sha=1864152619092e781fa36a401960c8e9ae42d6a364c44ee5f0b197ca5f3c0fcc
		image_sha=f8538784d0288b4133a99ac2a68443e4922ffde6343e80df56a5882364b9d499
		;;
	*) exit 2 ;;
esac
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/hkzd.XXXXXXXX")
cd "$work"
base=https://downloads.openwrt.org/releases/$version/targets/x86/64
fetch() {
	curl --retry 4 --retry-all-errors --max-time 300 -fsSL "$base/$1" -o "$2"
	echo "$3  $2" | sha256sum -c -
}

fetch "openwrt-sdk-$version-x86-64_gcc-${gcc}_musl.Linux-x86_64.tar.zst" sdk.tar.zst "$sdk_sha"
mkdir sdk
tar --zstd -xf sdk.tar.zst -C sdk --strip-components=1
cd sdk
mkdir -p package/luci-app-hkzd
cp -r "$repo"/{Makefile,root,htdocs} package/luci-app-hkzd/
# No target binaries are linked. Runtime dependencies are resolved by the router.
echo 'CONFIG_PACKAGE_luci-app-hkzd=m' >> .config
make defconfig
make -j2 package/luci-app-hkzd/compile V=s
mapfile -t packages < <(find bin -type f -name "luci-app-hkzd*.$ext")
[ "${#packages[@]}" = 1 ]
mkdir -p "$repo/dist"
cp "${packages[0]}" "$repo/dist/"
sha256sum "$repo/dist/"*."$ext"

if [ "${VM_TEST:-0}" = 1 ]; then
	cd "$work"
	fetch "openwrt-$version-x86-64-generic-ext4-combined.img.gz" disk.img.gz "$image_sha"
	# Some verified images have OpenWrt metadata following the gzip stream.
	gzip -dc disk.img.gz > disk.img || [ "$?" = 2 ]
	test -s disk.img
	python3 -u "$repo/tests/openwrt_vm.py" "$work/disk.img" "$repo/dist/"*."$ext"
fi
