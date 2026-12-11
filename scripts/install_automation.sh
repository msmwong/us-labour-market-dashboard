#!/usr/bin/env bash
# Install local weekly automation (Monday 00:00 UTC / 08:00 AM HKT) via cron, systemd, or launchd.
# Usage:
#   ./scripts/install_automation.sh [--cron | --systemd | --launchd] [--push] [--uninstall] [--dry-run]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
RUNNER="${REPO_DIR}/scripts/run_weekly_update.sh"

MODE=""
PUSH_FLAG=""
UNINSTALL=false
DRY_RUN=false

for arg in "$@"; do
  case "$arg" in
    --cron) MODE="cron" ;;
    --systemd) MODE="systemd" ;;
    --launchd) MODE="launchd" ;;
    --push) PUSH_FLAG=" --push" ;;
    --uninstall) UNINSTALL=true ;;
    --dry-run) DRY_RUN=true ;;
    -h|--help)
      echo "Usage: $0 [--cron | --systemd | --launchd] [--push] [--uninstall] [--dry-run]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [[ -z "${MODE}" ]]; then
  case "$(uname -s)" in
    Darwin) MODE="launchd" ;;
    Linux)
      if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
        MODE="systemd"
      else
        MODE="cron"
      fi
      ;;
    *) MODE="cron" ;;
  esac
fi

CRON_MARKER="# us-labour-market-dashboard-weekly"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
SERVICE_NAME="us-labour-market-dashboard"
LAUNCHD_LABEL="com.local.us-labour-market-dashboard"
LAUNCHD_PLIST="${HOME}/Library/LaunchAgents/${LAUNCHD_LABEL}.plist"

install_cron() {
  local line="0 0 * * 1 ${RUNNER}${PUSH_FLAG} ${CRON_MARKER}"
  if [[ "${UNINSTALL}" == "true" ]]; then
    if [[ "${DRY_RUN}" == "true" ]]; then
      echo "[dry-run] Would remove crontab line matching ${CRON_MARKER}"
      return
    fi
    (crontab -l 2>/dev/null | grep -v "${CRON_MARKER}" || true) | crontab -
    echo "Removed cron job."
    return
  fi
  if [[ "${DRY_RUN}" == "true" ]]; then
    echo "[dry-run] Would install crontab entry:"
    echo "  ${line}"
    return
  fi
  (crontab -l 2>/dev/null | grep -v "${CRON_MARKER}" || true; echo "${line}") | crontab -
  echo "Installed cron job: ${line}"
}

install_systemd() {
  local svc="${SYSTEMD_DIR}/${SERVICE_NAME}.service"
  local tmr="${SYSTEMD_DIR}/${SERVICE_NAME}.timer"
  if [[ "${UNINSTALL}" == "true" ]]; then
    if [[ "${DRY_RUN}" == "true" ]]; then
      echo "[dry-run] Would disable and remove ${svc} and ${tmr}"
      return
    fi
    systemctl --user disable --now "${SERVICE_NAME}.timer" 2>/dev/null || true
    rm -f "${svc}" "${tmr}"
    systemctl --user daemon-reload
    echo "Removed systemd user timer and service."
    return
  fi

  local svc_content="[Unit]
Description=US Labour Market Monitor Weekly FRED Refresh
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=${REPO_DIR}
ExecStart=${RUNNER}${PUSH_FLAG}
"
  local tmr_content="[Unit]
Description=Run US Labour Market Monitor refresh every Monday at 00:00 UTC (08:00 HKT)

[Timer]
OnCalendar=Mon *-*-* 00:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
"
  if [[ "${DRY_RUN}" == "true" ]]; then
    echo "[dry-run] Would write ${svc}:"
    echo "${svc_content}"
    echo "[dry-run] Would write ${tmr}:"
    echo "${tmr_content}"
    return
  fi
  mkdir -p "${SYSTEMD_DIR}"
  printf "%s" "${svc_content}" > "${svc}"
  printf "%s" "${tmr_content}" > "${tmr}"
  systemctl --user daemon-reload
  systemctl --user enable --now "${SERVICE_NAME}.timer"
  echo "Installed and enabled systemd timer: ${SERVICE_NAME}.timer"
}

install_launchd() {
  if [[ "${UNINSTALL}" == "true" ]]; then
    if [[ "${DRY_RUN}" == "true" ]]; then
      echo "[dry-run] Would unload and remove ${LAUNCHD_PLIST}"
      return
    fi
    launchctl unload "${LAUNCHD_PLIST}" 2>/dev/null || true
    rm -f "${LAUNCHD_PLIST}"
    echo "Removed launchd agent: ${LAUNCHD_PLIST}"
    return
  fi

  local args_xml="    <string>${RUNNER}</string>"
  if [[ -n "${PUSH_FLAG}" ]]; then
    args_xml="${args_xml}
    <string>--push</string>"
  fi

  local plist_content="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>
  <key>Label</key>
  <string>${LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
${args_xml}
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key>
    <integer>1</integer>
    <key>Hour</key>
    <integer>8</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>${REPO_DIR}/logs/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${REPO_DIR}/logs/launchd.err.log</string>
</dict>
</plist>
"
  if [[ "${DRY_RUN}" == "true" ]]; then
    echo "[dry-run] Would write ${LAUNCHD_PLIST}:"
    echo "${plist_content}"
    return
  fi
  mkdir -p "$(dirname "${LAUNCHD_PLIST}")" "${REPO_DIR}/logs"
  printf "%s" "${plist_content}" > "${LAUNCHD_PLIST}"
  launchctl unload "${LAUNCHD_PLIST}" 2>/dev/null || true
  launchctl load "${LAUNCHD_PLIST}"
  echo "Installed and loaded launchd agent: ${LAUNCHD_PLIST}"
}

case "${MODE}" in
  cron) install_cron ;;
  systemd) install_systemd ;;
  launchd) install_launchd ;;
  *)
    echo "Unsupported mode: ${MODE}" >&2
    exit 1
    ;;
esac
