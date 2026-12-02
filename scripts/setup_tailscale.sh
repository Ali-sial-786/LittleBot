#!/usr/bin/env bash
# LittleBot - its dashboard from anywhere, through Tailscale (docs/REMOTE.md). Only the family's own devices signed
# in to your Tailscale account can reach it; nothing is opened on your router and nothing goes on the public internet.
# One step at a time; nothing is installed or changed without a y from you.
#
#   scripts/setup_tailscale.sh            # = check: what is there and what is missing (changes nothing)
#   scripts/setup_tailscale.sh install    # step 1: Tailscale itself (its official installer, from tailscale.com)
#   scripts/setup_tailscale.sh up         # step 2: sign LittleBot in to your Tailscale account (prints a link)
#   scripts/setup_tailscale.sh operator   # step 3: let LittleBot (you, without sudo) read and set Tailscale's serve
#   scripts/setup_tailscale.sh serve      # step 4: https://<robot>.<tailnet>.ts.net -> the dashboard (127.0.0.1:8765)
#   scripts/setup_tailscale.sh off        # stop passing the dashboard on (Tailscale itself stays connected)
#
# Run it on the robot as the desktop user (the one LittleBot runs as). Before step 4, switch on "HTTPS
# Certificates" on the DNS page of https://login.tailscale.com/admin/dns (once per Tailscale account).
# Another dashboard port: LITTLEBOT_PORT=9000 scripts/setup_tailscale.sh serve
set -euo pipefail

PORT="${LITTLEBOT_PORT:-8765}"
TARGET="http://127.0.0.1:${PORT}"

have_cmd() { command -v "$1" >/dev/null 2>&1; }
ok() { echo "  ok       $*"; }
no() { echo "  missing  $*"; }
note() { echo "  note     $*"; }

ask_and_run() {  # $1: what it does; $2: the command line; $3: what to say about sudo ("" = no sudo)
  echo
  echo "$1:"
  echo
  echo "  $2"
  echo
  if [ ! -t 0 ]; then
    echo "(not on a terminal: nothing run)"
    return 1
  fi
  read -r -p "Run it now?${3:+ $3} [y/N] " answer
  case "$answer" in
    y|Y|yes|YES) bash -c "$2" ;;
    *) echo "Nothing changed."; return 1 ;;
  esac
}

json_field() {  # $1: python expression on `d` (the JSON on stdin); prints "" when it can't
  python3 -c "import json,sys
try:
    d=json.load(sys.stdin)
    v=$1
    print('' if v is None else v)
except Exception:
    print('')" 2>/dev/null || true
}

status_json() { tailscale status --json 2>/dev/null || true; }
backend_state() { status_json | json_field "d.get('BackendState')"; }
dns_name() { status_json | json_field "(d.get('Self') or {}).get('DNSName','').rstrip('.')"; }
serve_json() { tailscale serve status --json 2>/dev/null || true; }
funnel_on() {  # prints "yes" when Funnel is on for anything on this robot
  serve_json | json_field "'yes' if any((d.get('AllowFunnel') or {}).values()) else ''"
}
serving_here() {  # prints "yes" when https://<name>/ is passed on to the dashboard's port
  local name="$1"
  serve_json | json_field "'yes' if any(str(k).lower() == '${name}'.lower() + ':443'
      and str(((v or {}).get('Handlers') or {}).get('/',{}).get('Proxy','')).rstrip('/') in ('${TARGET}','http://localhost:${PORT}','127.0.0.1:${PORT}','localhost:${PORT}','${PORT}')
      for k,v in (d.get('Web') or {}).items()) else ''"
}

cmd_check() {
  echo "LittleBot away from home (Tailscale):"
  if ! have_cmd tailscale; then
    no "Tailscale; step 1: $0 install"
    return 0
  fi
  ok "tailscale ($(tailscale version 2>/dev/null | head -1))"
  local state name
  state=$(backend_state)
  case "$state" in
    Running) ok "connected to your Tailscale account" ;;
    NeedsLogin|NeedsMachineAuth|Stopped|"") no "connected (now: ${state:-not running}); step 2: $0 up"; return 0 ;;
    *) note "Tailscale says: $state" ;;
  esac
  name=$(dns_name)
  if [ -n "$name" ]; then ok "its name: $name"; else no "a MagicDNS name (switch MagicDNS on at https://login.tailscale.com/admin/dns)"; fi
  if tailscale serve status >/dev/null 2>&1; then
    ok "LittleBot can read Tailscale's serve settings without sudo"
  else
    no "LittleBot reading Tailscale's serve settings; step 3: $0 operator"
  fi
  if [ "$(funnel_on)" = yes ]; then
    no "Funnel OFF: Funnel is on, which puts things on the public internet. Run: tailscale funnel reset"
    note "until then LittleBot refuses its Tailscale address"
    return 0
  fi
  ok "Funnel is off (nothing on the public internet)"
  if [ -n "$name" ] && [ "$(serving_here "$name")" = yes ]; then
    ok "the dashboard is passed on: https://$name/"
    note "on a phone: install the Tailscale app, sign in to the same account, switch it on, open the address above"
  else
    no "the dashboard passed on to https://${name:-<robot>.ts.net}/; step 4: $0 serve"
  fi
}

cmd_install() {
  if have_cmd tailscale; then
    echo "Tailscale is already installed ($(tailscale version 2>/dev/null | head -1))."
    return 0
  fi
  ask_and_run "Install Tailscale with its official installer (it adds Tailscale's own package list to apt, so it is kept up to date with the rest of the system)" \
    "curl -fsSL https://tailscale.com/install.sh | sh" "It uses sudo (your password)."
}

cmd_up() {
  have_cmd tailscale || { echo "Install Tailscale first: $0 install"; exit 1; }
  if [ "$(backend_state)" = Running ]; then
    echo "LittleBot is already connected to Tailscale ($(dns_name))."
    return 0
  fi
  echo "This prints a link. Open it on your phone or computer and sign in to your Tailscale account (the same one"
  echo "your phone will use). Tailscale SSH stays off."
  ask_and_run "Sign LittleBot in to Tailscale" "sudo tailscale up" "It uses sudo (your password)."
}

cmd_operator() {
  have_cmd tailscale || { echo "Install Tailscale first: $0 install"; exit 1; }
  ask_and_run "Let $(id -un) (LittleBot) read Tailscale's state and set up serve without sudo" \
    "sudo tailscale set --operator=$(id -un)" "It uses sudo (your password)."
}

cmd_serve() {
  have_cmd tailscale || { echo "Install Tailscale first: $0 install"; exit 1; }
  if [ "$(backend_state)" != Running ]; then
    echo "Connect LittleBot to Tailscale first: $0 up"
    exit 1
  fi
  if [ "$(funnel_on)" = yes ]; then
    echo "Tailscale Funnel is on. It puts things on the public internet, and LittleBot's dashboard must never be."
    echo "Switch it off first: tailscale funnel reset"
    exit 1
  fi
  local name
  name=$(dns_name)
  echo "Before this: \"HTTPS Certificates\" must be on, on the DNS page of https://login.tailscale.com/admin/dns."
  echo "(Tailscale then publishes the robot's name, ${name:-<robot>.<tailnet>.ts.net}, in the public certificate logs;"
  echo "the name only, never anything on the robot.)"
  ask_and_run "Pass https://${name:-<robot>.ts.net}/ on to LittleBot's dashboard, for your Tailscale devices only (it stays set after a restart)" \
    "tailscale serve --bg --https=443 ${TARGET}" ""
  echo
  cmd_check
  echo
  echo "LittleBot notices within a minute (or press Check now on the dashboard's Away from home card)."
}

cmd_off() {
  have_cmd tailscale || { echo "Tailscale isn't installed: nothing to switch off."; return 0; }
  ask_and_run "Stop passing the dashboard on (Tailscale itself stays connected; '$0 serve' turns it back on)" \
    "tailscale serve --https=443 off" ""
}

case "${1:-check}" in
  check) cmd_check ;;
  install) cmd_install ;;
  up) cmd_up ;;
  operator) cmd_operator ;;
  serve) cmd_serve ;;
  off) cmd_off ;;
  -h|--help|help) sed -n '2,15p' "$0" ;;
  *) echo "Unknown step '$1'. Steps: check, install, up, operator, serve, off"; exit 2 ;;
esac
