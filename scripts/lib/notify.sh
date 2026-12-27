#scripts/lib/notify.sh
# notify.sh - WeCom (企业微信) robot transport for darwin-shell's dsh::notify.
#
# Mirrors old-fetch's send_wx_notification: WX_ROBOT_KEY -> the robot webhook,
# POST a text message, require HTTP 200 and errcode:0. Unlike the old inline
# string interpolation, JSON is built with jq (from PATH, overridable via
# DARWIN_SH_TOOL_JQ) so quotes/newlines in a message cannot corrupt the payload.
#
# Notification is strictly best-effort: every public function returns 0 on a
# transport failure after logging it, so a broken webhook never changes a
# fetch/clean/select/derive batch exit code.
#
# Libraries never exit; callers own control flow.

# Prevent double-sourcing.
if [ -n "${_DFX_NOTIFY_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_NOTIFY_LOADED=1

# Resolve jq: explicit DARWIN_SH_TOOL_JQ wins, else jq from PATH.
dfx::notify::jq_bin() {
  if [ -n "${DARWIN_SH_TOOL_JQ:-}" ] && command -v "$DARWIN_SH_TOOL_JQ" >/dev/null 2>&1; then
    printf '%s\n' "$DARWIN_SH_TOOL_JQ"
    return 0
  fi
  command -v jq 2>/dev/null
}

# Transport contract: <event> <name> on argv, full message on stdin.
dfx::notify::wecom_transport() {
  local event="$1" name="$2" message payload jq_bin
  message="$(cat)"
  jq_bin="$(dfx::notify::jq_bin)" || {
    dfx::log::error "notify: jq unavailable; cannot build WeCom payload"
    return 0
  }
  # Strip darwin-shell's generic "dsh::notify: " prefix from every rendered line;
  # the message already carries [OK]/[FAIL]/[STOP] and its own labels.
  payload="$(printf '%s' "$message" | "$jq_bin" -Rs \
    '{msgtype:"text",text:{content:(sub("\n$";"") | gsub("dsh::notify: "; ""))}}')" || {
    dfx::log::error "notify: failed to build WeCom payload"
    return 0
  }

  local key="${WX_ROBOT_KEY:-}"
  if [ -z "$key" ]; then
    dfx::log::error "notify: WX_ROBOT_KEY not set; skipping WeCom notification"
    return 0
  fi

  local url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=${key}"
  local curl_bin="${DARWIN_NOTIFY_CURL:-curl}"
  local response http_code body rc
  response=$("$curl_bin" -sS --max-time 10 --connect-timeout 5 \
    -w '\n%{http_code}' -X POST -H "Content-Type: application/json" \
    -d "$payload" "$url" 2>&1)
  rc=$?
  if [ "$rc" -ne 0 ]; then
    dfx::log::error "notify: WeCom curl failed (exit $rc): $response"
    return 0
  fi
  http_code="${response##*$'\n'}"
  body="${response%$'\n'*}"
  if [ "$http_code" != "200" ]; then
    dfx::log::error "notify: WeCom HTTP $http_code: $body"
    return 0
  fi
  if ! printf '%s' "$body" | "$jq_bin" -e '.errcode == 0' >/dev/null 2>&1; then
    dfx::log::error "notify: WeCom API error: $body"
    return 0
  fi
  dfx::log::info "notify: WeCom message sent ($event/$name)"
  return 0
}

# Initialise dsh::notify and register the wecom transport. Idempotent.
dfx::notify::setup() {
  if declare -F dsh::notify::send >/dev/null 2>&1; then
    return 0
  fi
  dfx::dsh::use notify >/dev/null 2>&1 || return 1
  dsh::notify::configure --max-chars 4096 >/dev/null 2>&1 || true
  dsh::notify::transport::register wecom dfx::notify::wecom_transport --limit 4096 >/dev/null 2>&1 || return 1
  declare -F dsh::notify::send >/dev/null 2>&1
}

# Coerce a counter to a non-negative integer (handles unset / junk values).
dfx::notify::_int() {
  local value="${1:-0}"
  [[ "$value" =~ ^[0-9]+$ ]] && printf '%s' "$value" || printf '0'
}

# Derive status from event + counter.* array, mirroring old-fetch's
# _notify_derive_status: fail/other -> partial, done -> success, skip -> skipped,
# otherwise empty; interrupt/error map to interrupted/failed.
# Usage: dfx::notify::derive_status <event> [result_array_name]
dfx::notify::derive_status() {
  local event="$1" result_name="${2:-RESULT}"
  local -n _dfx_notify_status_result="$result_name"
  local n_done n_fail n_other n_skip
  n_done="$(dfx::notify::_int "${_dfx_notify_status_result[counter.done]:-0}")"
  n_fail="$(dfx::notify::_int "${_dfx_notify_status_result[counter.fail]:-0}")"
  n_other="$(dfx::notify::_int "${_dfx_notify_status_result[counter.other]:-0}")"
  n_skip="$(dfx::notify::_int "${_dfx_notify_status_result[counter.skip]:-0}")"
  case "$event" in
    interrupt) printf '%s\n' interrupted ;;
    error)
      if [ "$n_done" -gt 0 ] && { [ "$n_fail" -gt 0 ] || [ "$n_other" -gt 0 ]; }; then
        printf '%s\n' partial
      else
        printf '%s\n' failed
      fi
      ;;
    done)
      if [ "$n_fail" -gt 0 ] || [ "$n_other" -gt 0 ]; then
        printf '%s\n' partial
      elif [ "$n_done" -gt 0 ]; then
        printf '%s\n' success
      elif [ "$n_skip" -gt 0 ]; then
        printf '%s\n' skipped
      else
        printf '%s\n' empty
      fi
      ;;
    *) printf '%s\n' "$event" ;;
  esac
}

# Send the current dsh::stats result through WeCom. Best-effort: returns 0.
# Usage: dfx::notify::send_result [event] [exit_code] [started_at] [result_array_name]
#   event      default derived from exit_code: 130 -> interrupt, !=0 -> error, else done
#   started_at epoch seconds (defaults to $STARTED_AT); duration is rendered as "<N>s"
#   result_array_name defaults to RESULT (counter.* keys)
dfx::notify::send_result() {
  local event="${1:-}" exit_code="${2:-0}" started_at="${3:-${STARTED_AT:-}}"
  local result_name="${4:-RESULT}"
  dfx::notify::setup >/dev/null 2>&1 || {
    dfx::log::error "notify: darwin-shell notify module unavailable"
    return 0
  }
  if [ -z "$event" ]; then
    case "$exit_code" in
      0) event="done" ;;
      130) event="interrupt" ;;
      *) event="error" ;;
    esac
  fi
  if declare -p "$result_name" >/dev/null 2>&1; then
    :
  else
    declare -gA "$result_name"
  fi
  local -n _dfx_notify_result="$result_name"

  local finished_at duration="unknown"
  finished_at="$(date +%s)"
  if [[ "$started_at" =~ ^[0-9]+$ ]] && [ "$started_at" -gt 0 ] && [ "$finished_at" -ge "$started_at" ]; then
    duration="$((finished_at - started_at))s"
  fi
  local status
  status="$(dfx::notify::derive_status "$event" "$result_name")"

  local label="${DFX_NOTIFY_SCRIPT:-$(basename "$0")}"
  if [ -n "${DFX_NOTIFY_ARGS:-}" ]; then
    label="$label $DFX_NOTIFY_ARGS"
  fi
  _dfx_notify_result[counter.script]="$label"
  _dfx_notify_result[counter.status]="$status"
  _dfx_notify_result[counter.duration]="$duration"
  _dfx_notify_result[counter.exit_code]="$exit_code"

  # Do not silence dsh::notify: transport success/failure lines go to stderr so
  # cron logs (>> run/cron/fetch_*.log 2>&1) show why a notification failed.
  dsh::notify::from_result "$result_name" --event "$event" --transport wecom || \
    dfx::log::error "notify: failed to send WeCom result ($event/$status)"
  return 0
}
