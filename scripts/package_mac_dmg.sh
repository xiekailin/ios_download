#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_NAME="XDownloaderMac.app"
SCHEME="${SCHEME:-XDownloaderMac}"
CONFIGURATION="${CONFIGURATION:-Release}"
PYINSTALLER_VENV="${PYINSTALLER_VENV:-/tmp/xdl-pyinstaller-venv}"
PYTHON="${PYINSTALLER_VENV}/bin/python"
PYINSTALLER="${PYINSTALLER_VENV}/bin/pyinstaller"
DMG_DIR="${DMG_DIR:-${ROOT_DIR}/dist/dmg}"
STAGE_DIR="${STAGE_DIR:-${ROOT_DIR}/dist/dmg-stage}"
PLAYWRIGHT_BROWSERS_DIR="${PYINSTALLER_VENV}/playwright-browsers"
BROWSER_ENTITLEMENTS="${ROOT_DIR}/scripts/macos-browser.entitlements.plist"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"
NOTARIZE="${NOTARIZE:-0}"

find_developer_id() {
  security find-identity -p codesigning -v 2>/dev/null \
    | awk -F'"' '/Developer ID Application/ {print $2; exit}'
}

prepare_pyinstaller() {
  if [[ ! -x "${PYINSTALLER}" ]]; then
    echo "Preparing PyInstaller venv..."
    rm -rf "${PYINSTALLER_VENV}"
    python3 -m venv "${PYINSTALLER_VENV}"
    "${PYTHON}" -m pip install -U pip pyinstaller
  fi

  "${PYTHON}" -m pip install \
    "fastapi>=0.135.1,<1.0.0" \
    "pydantic>=2.12.5,<3.0.0" \
    "uvicorn>=0.42.0,<1.0.0" \
    "httpx[socks]>=0.28.1,<1.0.0" \
    "playwright>=1.61.0,<2.0.0" \
    "python-multipart>=0.0.20,<1.0.0"

  PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_DIR}" "${PYTHON}" -m playwright install chromium
}

sign_path() {
  local path="$1"
  if [[ "${SIGN_IDENTITY}" == "-" ]]; then
    codesign --force --deep --entitlements "${BROWSER_ENTITLEMENTS}" --sign - "${path}"
  else
    codesign --force --deep --options runtime --timestamp \
      --entitlements "${BROWSER_ENTITLEMENTS}" --sign "${SIGN_IDENTITY}" "${path}"
  fi
}

smoke_test_bundled_chromium() {
  local app_path="$1"
  local browser_root chromium_executable
  browser_root="${app_path}/Contents/Resources/backend/xdownloader-backend/playwright-browsers"
  chromium_executable="$(find "${browser_root}" -type f -path '*/Contents/MacOS/*' ! -name '*Helper*' -perm -111 | head -n 1)"
  if [[ -z "${chromium_executable}" ]]; then
    echo "Bundled Chromium executable not found" >&2
    exit 1
  fi
  "${PYTHON}" - "${chromium_executable}" <<'PY'
import subprocess
import sys

subprocess.run(
    [sys.argv[1], "--headless", "--disable-gpu", "--no-sandbox", "--dump-dom", "about:blank"],
    check=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.PIPE,
    text=True,
    timeout=30,
)
PY
}

verify_mounted_dmg() {
  local dmg_path="$1"
  local mount_output mount_point
  hdiutil verify "${dmg_path}"
  mount_output="$(hdiutil attach -nobrowse -readonly "${dmg_path}")"
  echo "${mount_output}"
  mount_point="$(printf '%s\n' "${mount_output}" | awk '/\/Volumes\// {for (i=3;i<=NF;i++) {printf (i==3 ? $i : " "$i)}; print ""; exit}')"
  if [[ -z "${mount_point}" || ! -d "${mount_point}/${APP_NAME}" ]]; then
    echo "Mounted app not found in DMG" >&2
    [[ -n "${mount_point}" ]] && hdiutil detach "${mount_point}" >/dev/null || true
    exit 1
  fi
  test -x "${mount_point}/${APP_NAME}/Contents/MacOS/XDownloaderMac"
  test -x "${mount_point}/${APP_NAME}/Contents/Resources/backend/xdownloader-backend/xdownloader-backend"
  test -d "${mount_point}/${APP_NAME}/Contents/Resources/backend/xdownloader-backend/playwright-browsers"
  hdiutil detach "${mount_point}" >/dev/null
}

SIGN_IDENTITY="${SIGN_IDENTITY:-$(find_developer_id)}"
if [[ -z "${SIGN_IDENTITY}" ]]; then
  SIGN_IDENTITY="-"
fi

if [[ "${NOTARIZE}" == "1" && "${SIGN_IDENTITY}" == "-" ]]; then
  echo "NOTARIZE=1 requires a Developer ID Application signing identity." >&2
  exit 1
fi
if [[ "${NOTARIZE}" == "1" && -z "${NOTARY_PROFILE}" ]]; then
  echo "NOTARIZE=1 requires NOTARY_PROFILE, created by xcrun notarytool store-credentials." >&2
  exit 1
fi

echo "Building ${APP_NAME} (${CONFIGURATION})..."
xcodebuild -quiet \
  -project "${ROOT_DIR}/client/XDownloader.xcodeproj" \
  -scheme "${SCHEME}" \
  -configuration "${CONFIGURATION}" \
  build

BUILT_PRODUCTS_DIR="$(xcodebuild -showBuildSettings \
  -project "${ROOT_DIR}/client/XDownloader.xcodeproj" \
  -scheme "${SCHEME}" \
  -configuration "${CONFIGURATION}" 2>/dev/null \
  | awk -F'= ' '/BUILT_PRODUCTS_DIR =/ {print $2; exit}')"
SOURCE_APP="${BUILT_PRODUCTS_DIR}/${APP_NAME}"
if [[ ! -d "${SOURCE_APP}" ]]; then
  echo "Built app not found: ${SOURCE_APP}" >&2
  exit 1
fi

VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "${SOURCE_APP}/Contents/Info.plist")"
DMG_PATH="${DMG_DIR}/XDownloaderMac-${VERSION}.dmg"

prepare_pyinstaller

echo "Building backend onedir..."
(cd "${ROOT_DIR}" && "${PYINSTALLER}" --clean -y "${ROOT_DIR}/xdownloader-backend.spec")
if [[ ! -x "${ROOT_DIR}/dist/xdownloader-backend/xdownloader-backend" ]]; then
  echo "Backend executable not found: ${ROOT_DIR}/dist/xdownloader-backend/xdownloader-backend" >&2
  exit 1
fi
rm -rf "${ROOT_DIR}/dist/xdownloader-backend/playwright-browsers"
cp -R "${PLAYWRIGHT_BROWSERS_DIR}" "${ROOT_DIR}/dist/xdownloader-backend/playwright-browsers"

echo "Staging app..."
rm -rf "${STAGE_DIR}"
mkdir -p "${STAGE_DIR}" "${DMG_DIR}"
cp -R "${SOURCE_APP}" "${STAGE_DIR}/${APP_NAME}"
rm -rf "${STAGE_DIR}/${APP_NAME}/Contents/Resources/backend"
mkdir -p "${STAGE_DIR}/${APP_NAME}/Contents/Resources/backend"
cp -R "${ROOT_DIR}/dist/xdownloader-backend" "${STAGE_DIR}/${APP_NAME}/Contents/Resources/backend/"
ln -s /Applications "${STAGE_DIR}/Applications"

echo "Signing app with identity: ${SIGN_IDENTITY}"
sign_path "${STAGE_DIR}/${APP_NAME}"
codesign --verify --deep --strict "${STAGE_DIR}/${APP_NAME}"
smoke_test_bundled_chromium "${STAGE_DIR}/${APP_NAME}"

echo "Creating DMG..."
rm -f "${DMG_PATH}"
hdiutil create -volname "XDownloaderMac" -srcfolder "${STAGE_DIR}" -ov -format UDZO "${DMG_PATH}"

if [[ "${SIGN_IDENTITY}" != "-" ]]; then
  echo "Signing DMG..."
  codesign --force --timestamp --sign "${SIGN_IDENTITY}" "${DMG_PATH}"
fi

if [[ "${NOTARIZE}" == "1" ]]; then
  echo "Submitting DMG for notarization..."
  xcrun notarytool submit "${DMG_PATH}" --keychain-profile "${NOTARY_PROFILE}" --wait
  xcrun stapler staple "${DMG_PATH}"
fi

echo "Verifying DMG..."
verify_mounted_dmg "${DMG_PATH}"

echo "DMG: ${DMG_PATH}"
shasum -a 256 "${DMG_PATH}"
ls -lh "${DMG_PATH}"
