#!/usr/bin/env bash
set -euo pipefail

output=${1:-}
if [[ -n "$output" && "$output" != /* ]]; then
    output="$PWD/$output"
fi
cd "$(dirname "$0")/.."
version=${2:-0.3.1-dev}
version_code=${3:-20017}
release=false
if [[ -n "$output" ]]; then
    release=true
    : "${ANDROID_RELEASE_KEYSTORE:?Set ANDROID_RELEASE_KEYSTORE to the APK signing keystore}"
    : "${ANDROID_RELEASE_KEY_ALIAS:?Set ANDROID_RELEASE_KEY_ALIAS to the signing key alias}"
    : "${ANDROID_RELEASE_STORE_PASSWORD:?Set ANDROID_RELEASE_STORE_PASSWORD}"
    if [[ ! -r "$ANDROID_RELEASE_KEYSTORE" ]]; then
        printf 'Cannot read Android release keystore: %s\n' "$ANDROID_RELEASE_KEYSTORE" >&2
        exit 1
    fi
else
    output="$PWD/build/dist/verification/PortQuarry-$version-Android-arm64.apk"
fi
windows=false
exe= bat= cmd=
case "$(uname -s)" in
    Darwin) host=darwin-x86_64 ;;
    Linux) host=linux-x86_64 ;;
    # Git Bash or MSYS2 on Windows. The SDK ships .exe, .bat and .cmd launchers there.
    MINGW*|MSYS*|CYGWIN*) host=windows-x86_64; windows=true; exe=.exe; bat=.bat; cmd=.cmd ;;
    *) printf 'Unsupported Android build host\n' >&2; exit 1 ;;
esac
native_path() {
    if [[ "$windows" == true ]]; then cygpath -m "$1"; else printf '%s\n' "$1"; fi
}
if [[ "$windows" == true ]]; then
    sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-${LOCALAPPDATA:-}/Android/Sdk}}
    sdk=$(cygpath -u "$sdk")
else
    sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-$HOME/Library/Android/sdk}}
fi
tools="$sdk/build-tools/${ANDROID_BUILD_TOOLS_VERSION:-36.0.0}"
platform="$sdk/platforms/android-36/android.jar"
ndk=${ANDROID_NDK_HOME:-$sdk/ndk/28.1.13356709}
if [[ "$windows" == true ]]; then
    ndk=$(cygpath -u "$ndk")
    # OpenAL needs CMake and Ninja; use the SDK's copies when none is on PATH.
    if ! command -v cmake >/dev/null || ! command -v ninja >/dev/null; then
        for dir in "$sdk"/cmake/*/bin; do
            if [[ -x "$dir/cmake.exe" ]]; then PATH="$dir:$PATH"; fi
        done
        export PATH
    fi
fi
linker="$ndk/toolchains/llvm/prebuilt/$host/bin/aarch64-linux-android24-clang$cmd"
if [[ ! -e "$linker" || ! -x "$tools/aapt2$exe" || ! -f "$platform" ]]; then
    printf 'Install Android SDK Platform 36, Build Tools 36.0.0 and NDK 28.1.13356709, or configure their locations.\n' >&2
    exit 1
fi

work="$PWD/build/android"
mkdir -p "$work" "$(dirname "$output")"
stage=$(mktemp -d "$work/apk.XXXXXXXX")
trap 'rm -r -- "$stage"' EXIT
mkdir -p "$stage/classes" "$stage/package/lib/arm64-v8a" "$stage/package/assets"
mkdir -p "$stage/res/mipmap-nodpi"
cp sites/assets/icon.png "$stage/res/mipmap-nodpi/ic_launcher.png"
"$tools/aapt2$exe" compile --dir "$stage/res" -o "$stage/resources.zip"

set -- --locked --release --lib --target aarch64-linux-android --manifest-path mobile/Cargo.toml
if [[ ${PQ_ANDROID_JIT:-1} == 1 ]]; then
    set -- "$@" --features android-jit
fi
CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="$(native_path "$linker")" \
    CC_aarch64_linux_android="$(native_path "$linker")" \
    AR_aarch64_linux_android="$(native_path "${linker%/*}/llvm-ar$exe")" \
    cargo build "$@"
cp mobile/target/aarch64-linux-android/release/libportquarry_mobile.so \
    "$stage/package/lib/arm64-v8a/"
bash android/build-openal.sh "$ndk" "$work" "$stage"
"${linker%/*}/llvm-strip$exe" --strip-unneeded "$stage/package/lib/arm64-v8a/"*.so

if [[ -n ${PQ_BUZZBEE_IPA:-} ]]; then
    cp "$PQ_BUZZBEE_IPA" "$stage/package/assets/BuzzBee.ipa"
elif [[ $(uname -s) == Darwin ]]; then
    games/buzzbee/build.sh "$stage/package/assets/BuzzBee.ipa" >/dev/null
else
    printf 'Set PQ_BUZZBEE_IPA to BuzzBee.ipa built from this checkout on macOS, or taken from assets/BuzzBee.ipa in a released PortQuarry APK.\n' >&2
    exit 1
fi

javac --release 8 -classpath "$platform" -d "$stage/classes" android/src/dev/portquarry/android/*.java
jar cf "$stage/classes.jar" -C "$stage/classes" .
"$tools/d8$bat" --release --min-api 24 --lib "$platform" --output "$stage/package" "$stage/classes.jar"
set -- -I "$platform" --manifest android/AndroidManifest.xml \
    --version-name "$version" --version-code "$version_code" -o "$stage/base.apk"
if [[ "$release" == false ]]; then
    set -- --debug-mode "$@"
    # A test copy under another package name installs next to the released app.
    if [[ -n ${PQ_ANDROID_PACKAGE:-} ]]; then
        set -- --rename-manifest-package "$PQ_ANDROID_PACKAGE" "$@"
    fi
fi
"$tools/aapt2$exe" link "$@" "$stage/resources.zip"
cp LICENSE THIRD-PARTY-NOTICES.txt "$stage/package/assets/"
if command -v zip >/dev/null; then
    (cd "$stage/package" && zip -q -0 "$stage/base.apk" classes.dex lib/arm64-v8a/*.so assets/*.ipa assets/*.tar.bz2 \
        && zip -q "$stage/base.apk" assets/LICENSE assets/*NOTICES.txt)
else
    # Git Bash has no zip; Python's zipfile adds the same entries the same way.
    python=$(command -v python || command -v python3) || {
        printf 'Install zip or Python to package the APK.\n' >&2
        exit 1
    }
    (cd "$stage/package" && "$python" - "$(native_path "$stage/base.apk")" <<'EOF'
import glob, sys, zipfile
with zipfile.ZipFile(sys.argv[1], "a") as apk:
    for method, patterns in (
        (zipfile.ZIP_STORED, ("classes.dex", "lib/arm64-v8a/*.so", "assets/*.ipa", "assets/*.tar.bz2")),
        (zipfile.ZIP_DEFLATED, ("assets/LICENSE", "assets/*NOTICES.txt")),
    ):
        for pattern in patterns:
            for name in sorted(glob.glob(pattern)):
                apk.write(name, name.replace("\\", "/"), method)
EOF
    )
fi
"$tools/zipalign$exe" -f -P 16 4 "$stage/base.apk" "$stage/aligned.apk"

if [[ "$release" == true ]]; then
    sign_options=(--ks "$ANDROID_RELEASE_KEYSTORE" --ks-key-alias "$ANDROID_RELEASE_KEY_ALIAS"
        --ks-pass env:ANDROID_RELEASE_STORE_PASSWORD)
    if [[ -n "${ANDROID_RELEASE_KEY_PASSWORD:-}" ]]; then
        sign_options+=(--key-pass env:ANDROID_RELEASE_KEY_PASSWORD)
    fi
else
    key="$work/test.jks"
    if [[ ! -e "$key" ]]; then
        keytool -genkeypair -keystore "$key" -alias portquarry-local -keyalg RSA -keysize 2048 \
            -validity 3650 -dname 'CN=PortQuarry local testing' -storepass android -keypass android
    fi
    sign_options=(--ks "$key" --ks-key-alias portquarry-local --ks-pass pass:android --key-pass pass:android)
fi
"$tools/apksigner$bat" sign "${sign_options[@]}" --out "$stage/signed.apk" "$stage/aligned.apk"
"$tools/apksigner$bat" verify "$stage/signed.apk"
"$tools/zipalign$exe" -c -P 16 4 "$stage/signed.apk"
mv "$stage/signed.apk" "$output"
printf '%s\n' "$output"
