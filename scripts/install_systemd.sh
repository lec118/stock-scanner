#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
service_name="${STOCK_SCANNER_SERVICE:-krx-stock-scanner}"
if [[ ! "$service_name" =~ ^[a-zA-Z0-9_.@-]+$ ]]; then
  echo "ERROR: invalid service name" >&2
  exit 2
fi
python_bin="$project_root/.venv/bin/python"
service_user="${SUDO_USER:-$(id -un)}"
service_group="$(id -gn "$service_user")"

if [[ "$EUID" -eq 0 ]]; then
  root_cmd=()
else
  root_cmd=(sudo)
fi

systemd_quote() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  value="${value//%/%%}"
  printf '"%s"' "$value"
}

pythonpath_q="$(systemd_quote "PYTHONPATH=$project_root/src")"

# WorkingDirectory= does not accept shell-style quoting: systemd treats the
# quote as part of the path and then rejects it as non-absolute. This project
# is installed below /root without whitespace, so write path directives
# literally and fail closed if a future install location needs escaping.
if [[ "$project_root" =~ [[:space:]\\\"] ]] || [[ "$python_bin" =~ [[:space:]\\\"] ]]; then
  echo "ERROR: project path contains characters unsupported by this unit writer" >&2
  exit 2
fi
project_root_unit="${project_root//%/%%}"
python_bin_unit="${python_bin//%/%%}"

if [[ ! -x "$python_bin" ]]; then
  python3 -m venv "$project_root/.venv"
fi
if [[ ! -f "$project_root/.env" ]]; then
  echo "ERROR: $project_root/.env is missing" >&2
  exit 2
fi

# A previous release could leave both unit names installed. Never run two
# daily schedulers for this project, and never stop a unit from another path.
for other_service in stock-scanner krx-stock-scanner; do
  if [[ "$other_service" == "$service_name" ]]; then
    continue
  fi
  if ! systemctl list-unit-files "$other_service.service" --no-legend 2>/dev/null | grep -q "^$other_service.service"; then
    continue
  fi
  other_root="$(systemctl show -P WorkingDirectory "$other_service.service" 2>/dev/null || true)"
  if systemctl is-active --quiet "$other_service.service" || systemctl is-enabled --quiet "$other_service.service"; then
    if [[ "$other_root" != "$project_root" ]]; then
      echo "ERROR: $other_service.service also exists at '$other_root'; inspect it before deploying" >&2
      exit 2
    fi
    echo "Disabling duplicate scanner unit: $other_service.service"
    "${root_cmd[@]}" systemctl disable --now "$other_service.service"
  fi
done

unit_file="$(mktemp)"
refresh_unit="$(mktemp)"
refresh_timer="$(mktemp)"
trap 'rm -f "$unit_file" "$refresh_unit" "$refresh_timer"' EXIT
cat >"$unit_file" <<EOF
[Unit]
Description=KRX and US stock recommendation scanner
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$service_user
Group=$service_group
WorkingDirectory=$project_root_unit
EnvironmentFile=-/etc/environment
Environment=$pythonpath_q
ExecStart=$python_bin_unit -m stock_scanner.cli run --market=all
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

"${root_cmd[@]}" install -m 0644 "$unit_file" "/etc/systemd/system/$service_name.service"

cat >"$refresh_unit" <<EOF
[Unit]
Description=Refresh KRX & US scanner universe
After=network-online.target

[Service]
Type=oneshot
User=$service_user
Group=$service_group
WorkingDirectory=$project_root_unit
Environment=$pythonpath_q
ExecStart=$python_bin_unit -m stock_scanner.cli refresh-universe --market=all
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
UMask=0077
EOF

cat >"$refresh_timer" <<EOF
[Unit]
Description=Refresh KRX and US scanner universes

[Timer]
OnCalendar=Mon..Fri *-*-* 16:40:00 Asia/Seoul
Persistent=true

[Install]
WantedBy=timers.target
EOF

"${root_cmd[@]}" install -m 0644 "$refresh_unit" /etc/systemd/system/krx-stock-universe.service
"${root_cmd[@]}" install -m 0644 "$refresh_timer" /etc/systemd/system/krx-stock-universe.timer
"${root_cmd[@]}" systemctl daemon-reload
"${root_cmd[@]}" systemctl enable "$service_name.service"
"${root_cmd[@]}" systemctl enable --now krx-stock-universe.timer
"${root_cmd[@]}" systemctl restart "$service_name.service"
"${root_cmd[@]}" systemctl --no-pager --full status "$service_name.service"
"${root_cmd[@]}" systemctl --no-pager --full status krx-stock-universe.timer
