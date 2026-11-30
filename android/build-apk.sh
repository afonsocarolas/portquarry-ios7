#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-$HOME/Library/Android/sdk}}
tools="$sdk/build-tools/${ANDROID_BUILD_TOOLS_VERSION:-36.0.0}"
platform="$sdk/platforms/android-36/android.jar"
ndk=${ANDROID_NDK_HOME:-$sdk/ndk/28.1.13356709}
case "$(uname -s)" in
    Darwin) host=darwin-x86_64 ;;
    Linux) host=linux-x86_64 ;;
    *) printf 'Unsupported Android build host\n' >&2; exit 1 ;;
esac
linker="$ndk/toolchains/llvm/prebuilt/$host/bin/aarch64-linux-android24-clang"
if [[ ! -x "$linker" || ! -x "$tools/aapt2" || ! -f "$platform" ]]; then
    printf 'Install Android SDK Platform 36, Build Tools 36.0.0 and NDK 28.1.13356709, or configure their locations.\n' >&2
    exit 1
fi

work="$PWD/build/android"
output="$PWD/build/dist/verification/PortQuarry-0.2.0-dev-Android-arm64.apk"
mkdir -p "$work" "$(dirname "$output")"
stage=$(mktemp -d "$work/apk.XXXXXXXX")
trap 'rm -r -- "$stage"' EXIT
mkdir -p "$stage/classes" "$stage/package/lib/arm64-v8a" "$stage/package/assets"

CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="$linker" cargo build --locked --release --lib \
    --target aarch64-linux-android --manifest-path mobile/Cargo.toml
cp mobile/target/aarch64-linux-android/release/libportquarry_mobile.so \
    "$stage/package/lib/arm64-v8a/"
"${linker%/*}/llvm-strip" --strip-unneeded "$stage/package/lib/arm64-v8a/libportquarry_mobile.so"

if [[ -n ${PQ_BUZZBEE_IPA:-} ]]; then
    cp "$PQ_BUZZBEE_IPA" "$stage/package/assets/BuzzBee.ipa"
elif [[ $(uname -s) == Darwin ]]; then
    games/buzzbee/build.sh "$stage/package/assets/BuzzBee.ipa" >/dev/null
else
    printf 'Set PQ_BUZZBEE_IPA to BuzzBee.ipa built from this checkout on macOS.\n' >&2
    exit 1
fi

javac --release 8 -classpath "$platform" -d "$stage/classes" android/src/dev/portquarry/android/*.java
jar cf "$stage/classes.jar" -C "$stage/classes" .
"$tools/d8" --release --min-api 24 --lib "$platform" --output "$stage/package" "$stage/classes.jar"
"$tools/aapt2" link --debug-mode -I "$platform" --manifest android/AndroidManifest.xml \
    --version-name 0.2.0-dev --version-code 20000 -o "$stage/base.apk"
(cd "$stage/package" && zip -q -0 "$stage/base.apk" classes.dex lib/arm64-v8a/libportquarry_mobile.so assets/BuzzBee.ipa)
"$tools/zipalign" -f -P 16 4 "$stage/base.apk" "$stage/aligned.apk"

key="$work/test.jks"
if [[ ! -e "$key" ]]; then
    keytool -genkeypair -keystore "$key" -alias portquarry-local -keyalg RSA -keysize 2048 \
        -validity 3650 -dname 'CN=PortQuarry local testing' -storepass android -keypass android
fi
"$tools/apksigner" sign --ks "$key" --ks-key-alias portquarry-local --ks-pass pass:android \
    --key-pass pass:android --out "$stage/signed.apk" "$stage/aligned.apk"
"$tools/apksigner" verify "$stage/signed.apk"
"$tools/zipalign" -c -P 16 4 "$stage/signed.apk"
mv "$stage/signed.apk" "$output"
printf '%s\n' "$output"
