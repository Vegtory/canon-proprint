#!/bin/zsh
# Builds dist/ProPrint.app and dist/ProPrint-<version>.dmg.  Usage: packaging/build.sh [version]
# Needs the Xcode command line tools and a Python 3.11+ (PYTHON=… to choose one).
# Set SIGN_ID="Developer ID Application: …" to sign for other Macs; default is ad-hoc.
set -euo pipefail
cd "${0:A:h}/.."
VERSION=${1:-1.0.0}
MIN_OS=14.0
SIGN_ID=${SIGN_ID:--}
B=$PWD/build/app
APP=$PWD/dist/ProPrint.app
VENV=$PWD/build/venv

if [ ! -x $VENV/bin/pyinstaller ] || [ packaging/requirements.txt -nt $VENV/.ok ]; then
  ${PYTHON:-python3.11} -m venv --clear $VENV
  $VENV/bin/pip install -q -r packaging/requirements.txt
  touch $VENV/.ok
fi
rm -rf $B $APP; mkdir -p $B dist

echo "== server"
# OpenSSL, lzma and sqlite are unused, and Homebrew builds them for this exact macOS only.
$VENV/bin/pyinstaller --noconfirm --log-level WARN --onedir --console --name proprint-server \
  --paths . --add-data "$PWD/proprint/templates:proprint/templates" \
  --exclude-module ssl --exclude-module _ssl --exclude-module _hashlib --exclude-module _lzma \
  --exclude-module sqlite3 --exclude-module tkinter --exclude-module readline --exclude-module matplotlib \
  --distpath $B --workpath $B/work --specpath $B packaging/backend.py
# PyInstaller also copies Homebrew's LittleCMS if there is one; the app uses the one that comes with Pillow.
rm -f $B/proprint-server/_internal/liblcms2.dylib

echo "== app"
mkdir -p $APP/Contents/{MacOS,Resources}
swiftc -O -swift-version 5 -target $(uname -m)-apple-macos$MIN_OS -o $APP/Contents/MacOS/ProPrint packaging/main.swift
ditto $B/proprint-server $APP/Contents/Resources/backend
$VENV/bin/python packaging/make_icon.py $B/ProPrint.iconset
iconutil -c icns -o $APP/Contents/Resources/ProPrint.icns $B/ProPrint.iconset
cat > $APP/Contents/Info.plist <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>nl.wjvegt.proprint</string>
  <key>CFBundleName</key><string>ProPrint</string>
  <key>CFBundleExecutable</key><string>ProPrint</string>
  <key>CFBundleIconFile</key><string>ProPrint</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>$MIN_OS</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.photography</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>NSDesktopFolderUsageDescription</key><string>Test renders are saved on the Desktop, and photos can be opened from there.</string>
  <key>NSDocumentsFolderUsageDescription</key><string>To open photos stored in Documents.</string>
  <key>NSDownloadsFolderUsageDescription</key><string>To open photos stored in Downloads.</string>
  <key>CFBundleDocumentTypes</key><array><dict>
    <key>CFBundleTypeName</key><string>Image</string>
    <key>CFBundleTypeRole</key><string>Viewer</string>
    <key>LSHandlerRank</key><string>Alternate</string>
    <key>LSItemContentTypes</key><array><string>public.image</string></array>
  </dict></array>
</dict></plist>
P

echo "== check: nothing outside the bundle or macOS is linked, and everything runs on macOS $MIN_OS"
bad=0
while read -r f; do
  file -b $f | grep -q Mach-O || continue
  if otool -L $f | tail -n +2 | grep -E '^\s+(/opt|/usr/local|/Users|/Library/Frameworks)'; then echo "  ^ in $f"; bad=1; fi
  m=$(otool -l $f | awk '/LC_BUILD_VERSION/{b=1} b&&/minos/{print $2; exit}')
  if [ -n "$m" ] && [ "$(printf '%s\n' $m $MIN_OS | sort -V | tail -1)" != $MIN_OS ]; then echo "  needs macOS $m: $f"; bad=1; fi
done < <(find $APP -type f)
[ $bad = 0 ] || { echo "Not standalone, stopping."; exit 1; }

echo "== sign"
opts=(--force --sign "$SIGN_ID")
[ "$SIGN_ID" = - ] || opts+=(--options runtime --timestamp --entitlements packaging/entitlements.plist)
while read -r f; do
  file -b $f | grep -q Mach-O && codesign $opts $f 2>/dev/null
done < <(find $APP/Contents/Resources/backend -type f) || true
codesign $opts $APP
codesign --verify --deep --strict $APP

echo "== dmg"
rm -rf $B/dmg; mkdir $B/dmg
ditto $APP $B/dmg/ProPrint.app
ln -s /Applications $B/dmg/Applications
hdiutil create -quiet -ov -volname ProPrint -srcfolder $B/dmg -format UDZO dist/ProPrint-$VERSION.dmg
du -sh $APP dist/ProPrint-$VERSION.dmg
