#scripts/lib/notify.sh
# notify.sh - WeCom (企业微信) robot transport for darwin-shell's dsh::notify.
#
# Mirrors old-fetch's send_wx_notification: WX_ROBOT_KEY -> the robot webhook,
# POST a text message, require HTTP 200 and errcode:0. Unlike the old inline
# string interpolation, JSON is built with the vendored jq so quotes/newlines
# in a message cannot corrupt the payload.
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

# Resolve jq: explicit DARWIN_SH_TOOL_JQ wins, else the vendored binary.
dfx::notify::jq_bin() {
  if [ -n "${DARWIN_SH_TOOL_JQ:-}" ] && command -v "$DARWIN_SH_TOOL_JQ" >/dev/null 2>&1; then
    printf '%s\n' "$DARWIN_SH_TOOL_JQ"
    return 0
  fi
  local vendored="${DFX_PROJECT_DIR:-.}/tools/jq.exe"
  if [ -x "$vendored" ]; then
    printf '%s\n' "$vendored"
    return 0
  fi
  if [ -x "${vendored%.exe}" ]; then
    printf '%s\n' "${vendored%.exe}"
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
  payload="$(printf '%s' "$message" | "$jq_bin" -Rs \
    '{msgtype:"text",text:{content:(sub("\n$";""))}}')" || {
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

# Send the current dsh::stats result through WeCom. Best-effort: returns 0.
# Usage: dfx::notify::send_result [result_array_name]  (default: RESULT)
dfx::notify::send_result() {
  local result_name="${1:-RESULT}"
  dfx::notify::setup >/dev/null 2>&1 || {
    dfx::log::error "notify: darwin-shell notify module unavailable"
    return 0
  }
  declare -p "$result_name" >/dev/null 2>&1 || {
    dfx::log::error "notify: result array $result_name not declared"
    return 0
  }
  dsh::notify::from_result "$result_name" --event done --transport wecom >/dev/null 2>&1 || \
    dfx::log::error "notify: failed to send WeCom result"
  return 0
}
