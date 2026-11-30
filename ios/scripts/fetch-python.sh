#!/bin/sh
# Fetch the CPython iOS support package that the app embeds (BeeWare Python-Apple-support).
set -e
cd "$(dirname "$0")/../.."
VERSION=3.14-b14  # update THIRD-PARTY-NOTICES.txt when the bundled versions change
ARCHIVE=Python-3.14-iOS-support.b14.tar.gz
SHA256=703ff822529f46edcbcd8b88096b2544f6990f3109ad38b4b4b61bb489a7c1ee
TARGET=build/ios-python
if [ -d "$TARGET/support/Python.xcframework" ] && [ "$(cat "$TARGET/support/.version" 2>/dev/null)" = "$VERSION" ]; then
    exit 0
fi
mkdir -p "$TARGET"
if [ ! -f "$TARGET/$ARCHIVE" ]; then
    curl -fL --retry 3 -o "$TARGET/$ARCHIVE.partial" \
        "https://github.com/beeware/Python-Apple-support/releases/download/$VERSION/$ARCHIVE"
    mv "$TARGET/$ARCHIVE.partial" "$TARGET/$ARCHIVE"
fi
echo "$SHA256  $TARGET/$ARCHIVE" | shasum -a 256 -c - >/dev/null || {
    echo "error: $ARCHIVE does not match its pinned SHA-256" >&2
    exit 1
}
rm -rf "$TARGET/support"
mkdir "$TARGET/support"
tar -xzf "$TARGET/$ARCHIVE" -C "$TARGET/support"
echo "$VERSION" > "$TARGET/support/.version"
