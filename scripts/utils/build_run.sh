#!/usr/bin/env bash
# scripts/utils/build_run.sh
#
# 宿主机一键更新 darwin-fetcher：
#   git pull -> 分类检测变动 -> 按需 rebuild / 热加载 -> 验证
#
# 用法：
#   bash scripts/utils/build_run.sh            # 执行完整更新
#   bash scripts/utils/build_run.sh --check    # 只比对指纹，不 pull / 不 build
#
# 安全闸门（在 do_pull / rebuild / 替换容器之前）：
#   检测容器内是否仍有抓取/清洗/select/derive/维护任务在运行；若有则在
#   命令行打印 WARN 与进程清单并立即退出，避免替换容器时中断正在进行的
#   任务或让代码与运行中任务错配。
#
# 变动分类（关键设计）：
#   1. 代码指纹 —— src/ scripts/ docker/Dockerfile pyproject.toml uv.lock git HEAD
#      这些走 COPY 进镜像，变化必须 rebuild + 替换容器。
#   2. 配置指纹 —— .env + cron/（实际 bind mount 的源文件路径）
#      二者是 mount，改宿主机文件即时生效，无需 rebuild；
#      仅在容器内触发一次 crontab 重载（watchdog 30s 自动重载是兜底）。
#
# 状态文件放仓库外，保存两类指纹，避免重复操作。
# 路径 / 镜像名全部走 DFX_DEPLOY_* 环境变量，配置与代码分离。
#
# 可用环境变量（覆盖下方默认值）：
#   DFX_DEPLOY_PROJECT_DIR / DFX_DEPLOY_IMAGE / DFX_DEPLOY_CONTAINER
#   DFX_DEPLOY_ENV_FILE / DFX_DEPLOY_DATA_DIR / DFX_DEPLOY_LOG_DIR
#   DFX_DEPLOY_CRON_LOG_DIR / DFX_DEPLOY_CRON_DIR / DFX_DEPLOY_STATE
#   DFX_DEPLOY_STOP_TIMEOUT / DFX_DEPLOY_OLD_DATA_DIR
#   DFX_DEPLOY_RESTART_POLICY（容器重启策略，默认 unless-stopped）
#   DFX_DEPLOY_TASK_PATTERN（容器内任务进程正则，默认覆盖全部业务脚本/入口）

set -euo pipefail

# ============ 配置区（环境变量可覆盖）============
DFX_DEPLOY_PROJECT_DIR="${DFX_DEPLOY_PROJECT_DIR:-/data/work/darwin-fetcher}"
DFX_DEPLOY_IMAGE="${DFX_DEPLOY_IMAGE:-darwin-fetcher:dev}"
DFX_DEPLOY_CONTAINER="${DFX_DEPLOY_CONTAINER:-darwin-fetcher}"
DFX_DEPLOY_ENV_FILE="${DFX_DEPLOY_ENV_FILE:-$DFX_DEPLOY_PROJECT_DIR/.env}"
DFX_DEPLOY_DATA_DIR="${DFX_DEPLOY_DATA_DIR:-/data/data}"
DFX_DEPLOY_LOG_DIR="${DFX_DEPLOY_LOG_DIR:-/data/logs}"
DFX_DEPLOY_CRON_LOG_DIR="${DFX_DEPLOY_CRON_LOG_DIR:-$DFX_DEPLOY_LOG_DIR/cron}"
DFX_DEPLOY_CRON_DIR="${DFX_DEPLOY_CRON_DIR:-$DFX_DEPLOY_PROJECT_DIR/cron}"
DFX_DEPLOY_STATE="${DFX_DEPLOY_STATE:-/data/work/.darwin-fetcher-deploy-state}"
DFX_DEPLOY_STOP_TIMEOUT="${DFX_DEPLOY_STOP_TIMEOUT:-60}"
# 可选历史数据挂载：宿主机目录存在才挂，不存在则跳过（不报致命错）
DFX_DEPLOY_OLD_DATA_DIR="${DFX_DEPLOY_OLD_DATA_DIR:-/data/backup/data/raw}"
# 容器重启策略：系统重启后 daemon 会自动拉起容器；维护时手工 docker stop 不会自启
DFX_DEPLOY_RESTART_POLICY="${DFX_DEPLOY_RESTART_POLICY:-unless-stopped}"
# 容器内「业务任务」进程特征：一次性编排脚本、wrapper、常驻消费脚本与 python 入口。
# 不按「所有 python 进程」判定，避免把 supervisord / cron / cron-watch 误当成任务。
DFX_DEPLOY_TASK_PATTERN="${DFX_DEPLOY_TASK_PATTERN:-scripts/(fetch_batch|fetch_wrapper|clean_batch|clean_wrapper|clean_consumer|clean_event_consumer|select_batch|select_wrapper|derive_batch|derive_wrapper|slice_hist|repair_fetch|rotate_logs)\\.sh|darwin_fetcher\\.(share|fetcher|cleaner|selector|derive)|darwin-(fetch|clean|select)\\b}"
# ================================================

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*"; }
warn() { log "WARN: $*" >&2; }
die() { log "ERROR: $*" >&2; exit 1; }

# 代码指纹：进入镜像的内容，变化需 rebuild + 替换容器
code_fingerprint() {
  local dir="$1"
  (
    cd "$dir"
    {
      printf 'IMAGE=%s\n' "$DFX_DEPLOY_IMAGE"
      # 可选挂载的目录是否存在 → 影响 docker run 参数，纳入指纹
      if [ -d "$DFX_DEPLOY_OLD_DATA_DIR" ]; then
        printf 'OLD_DATA_MOUNT=1\n'
      else
        printf 'OLD_DATA_MOUNT=0\n'
      fi
      git rev-parse HEAD 2>/dev/null || printf 'no-git\n'
      find src scripts -type f \
        ! -name '*.pyc' ! -name '*.pyo' ! -path '*/__pycache__/*' -print0 2>/dev/null \
        | sort -z | xargs -0 -r sha256sum
      for f in docker/Dockerfile pyproject.toml uv.lock; do
        [ -f "$f" ] && sha256sum "$f"
      done
    } | sha256sum | cut -d' ' -f1
  )
}

# 配置指纹：仅 bind mount 的源文件，变化实时生效，无需 rebuild
config_fingerprint() {
  {
    [ -f "$DFX_DEPLOY_ENV_FILE" ] && sha256sum "$DFX_DEPLOY_ENV_FILE"
    find "$DFX_DEPLOY_CRON_DIR" -type f -print0 2>/dev/null \
      | sort -z | xargs -0 -r sha256sum
  } | sha256sum | cut -d' ' -f1
}

# 状态文件：CODE / CONFIG 两行；旧格式（单 hash）读不出，会触发一次 rebuild
state_code=""
state_config=""
load_state() {
  state_code=""
  state_config=""
  [ -f "$DFX_DEPLOY_STATE" ] || return 0
  local line
  while IFS= read -r line; do
    case "$line" in
      CODE=*)   state_code="${line#CODE=}" ;;
      CONFIG=*) state_config="${line#CONFIG=}" ;;
    esac
  done < "$DFX_DEPLOY_STATE"
}

save_state() {
  printf 'CODE=%s\nCONFIG=%s\n' "$1" "$2" > "$DFX_DEPLOY_STATE"
}

preflight() {
  command -v docker >/dev/null || die "docker 命令不可用"
  docker info >/dev/null 2>&1 || die "Docker daemon 不可用（请检查 systemctl status docker）"
  command -v git >/dev/null || die "git 命令不可用"
  [ -d "$DFX_DEPLOY_PROJECT_DIR/.git" ] || die "不是 git 仓库: $DFX_DEPLOY_PROJECT_DIR"
  [ -f "$DFX_DEPLOY_ENV_FILE" ] || die "缺少 .env: $DFX_DEPLOY_ENV_FILE"
  [ -f "$DFX_DEPLOY_PROJECT_DIR/docker/Dockerfile" ] || die "缺少 docker/Dockerfile"
  [ -d "$DFX_DEPLOY_CRON_DIR" ] || die "缺少 cron 目录: $DFX_DEPLOY_CRON_DIR"
  mkdir -p "$DFX_DEPLOY_DATA_DIR" "$DFX_DEPLOY_LOG_DIR" "$DFX_DEPLOY_CRON_LOG_DIR"
}

# 安全闸门：容器仍有业务任务运行时拒绝更新（含 git pull / rebuild / 换容器）。
assert_no_active_tasks() {
  local running
  # 容器不存在时 docker exec 失败，running 为空 -> 首次部署放行
  running="$(docker exec "$DFX_DEPLOY_CONTAINER" ps -eo pid,args 2>/dev/null \
    | grep -E "$DFX_DEPLOY_TASK_PATTERN" \
    | grep -vE 'grep -E|ps -eo' \
    | cut -c1-200 || true)"
  [ -n "$running" ] || return 0

  warn "build_run 已中止：容器 $DFX_DEPLOY_CONTAINER 仍有任务在运行，请等待结束后重试"
  printf '%s\n' "$running" >&2
  die "容器 $DFX_DEPLOY_CONTAINER 有任务在运行，已退出（未 pull / 未 rebuild / 未替换容器）"
}

do_pull() {
  log "git pull --ff-only ..."
  git -C "$DFX_DEPLOY_PROJECT_DIR" pull --ff-only ||
    die "git pull 失败：可能有未提交改动或本地分叉，请先手动处理"
}

rebuild() {
  log "docker build -> $DFX_DEPLOY_IMAGE ..."
  docker build -f "$DFX_DEPLOY_PROJECT_DIR/docker/Dockerfile" \
    -t "$DFX_DEPLOY_IMAGE" "$DFX_DEPLOY_PROJECT_DIR" || die "docker build 失败"
}

replace_container() {
  local name="$DFX_DEPLOY_CONTAINER"
  if docker ps -a --format '{{.Names}}' | grep -qx "$name"; then
    log "stopping $name (grace ${DFX_DEPLOY_STOP_TIMEOUT}s) ..."
    docker stop -t "$DFX_DEPLOY_STOP_TIMEOUT" "$name" >/dev/null || true
    docker rm "$name" >/dev/null || die "删除旧容器失败"
  fi
  # 可选挂载：宿主机历史数据目录存在才挂到 /opt/darwin/data/old
  # 用数组累积 -v 参数，避免空字符串被当成一个无效参数传给 docker
  local -a volume_args=()
  if [ -d "$DFX_DEPLOY_OLD_DATA_DIR" ]; then
    volume_args+=( -v "$DFX_DEPLOY_OLD_DATA_DIR:/opt/darwin/data/old" )
    log "挂载历史数据: $DFX_DEPLOY_OLD_DATA_DIR -> /opt/darwin/data/old"
  else
    log "跳过历史数据挂载（宿主机不存在: $DFX_DEPLOY_OLD_DATA_DIR）"
  fi

  log "starting $name (restart=$DFX_DEPLOY_RESTART_POLICY) ..."
  docker run -d \
    --name "$name" \
    --restart "$DFX_DEPLOY_RESTART_POLICY" \
    --env-file "$DFX_DEPLOY_ENV_FILE" \
    -v "$DFX_DEPLOY_ENV_FILE:/opt/darwin/.env:ro" \
    -v "$DFX_DEPLOY_DATA_DIR:/opt/darwin/data" \
    -v "$DFX_DEPLOY_LOG_DIR:/opt/darwin/run/logs" \
    -v "$DFX_DEPLOY_CRON_LOG_DIR:/opt/darwin/run/cron" \
    -v "$DFX_DEPLOY_CRON_DIR:/opt/darwin/cron:ro" \
    "${volume_args[@]}" \
    "$DFX_DEPLOY_IMAGE" >/dev/null || die "docker run 失败"
}

# 仅配置变动：不 rebuild，触发一次 crontab 重载（watchdog 是兜底）
reload_config() {
  if docker ps --format '{{.Names}}' | grep -qx "$DFX_DEPLOY_CONTAINER"; then
    log "触发 crontab 立即重载（.env 已由 mount 实时生效）..."
    docker exec "$DFX_DEPLOY_CONTAINER" /usr/local/bin/load-crontab.sh \
      || log "WARN: 重载失败，watchdog 会在 30s 内重试"
  else
    log "容器未运行，配置变更会在下次启动时生效"
  fi
}

verify() {
  log "容器状态:"
  docker ps --filter "name=$DFX_DEPLOY_CONTAINER" \
    --format 'table {{.Names}}\t{{.Status}}'
  log "supervisor 进程:"
  docker exec "$DFX_DEPLOY_CONTAINER" supervisorctl status || true
  log "crontab 头部（应无明文 token，只有 BASH_ENV）:"
  docker exec "$DFX_DEPLOY_CONTAINER" su - darwin -c 'crontab -l | head -6' || true
}

main() {
  local check_only=0
  case "${1:-}" in
    --check|-n) check_only=1 ;;
    '') ;;
    *) die "用法: $0 [--check]" ;;
  esac

  preflight
  local code_before config_before code_after config_after
  code_before="$(code_fingerprint "$DFX_DEPLOY_PROJECT_DIR")"
  config_before="$(config_fingerprint)"
  load_state

  if [ "$check_only" -eq 1 ]; then
    local sc="${state_code:-无}" cc="${state_config:-无}"
    log "[check] code:   ${code_before:0:12} (上次 ${sc:0:12})"
    log "[check] config: ${config_before:0:12} (上次 ${cc:0:12})"
    if [ "$state_code" != "$code_before" ]; then
      log "[check] -> 代码/挂载参数有变动，将 rebuild + 替换容器"
    fi
    if [ "$state_config" != "$config_before" ]; then
      log "[check] -> 配置有变动，仅热加载，不 rebuild"
    fi
    if [ "$state_code" = "$code_before" ] && [ "$state_config" = "$config_before" ]; then
      log "[check] -> 无变动"
    fi
    return 0
  fi

  assert_no_active_tasks
  do_pull
  code_after="$(code_fingerprint "$DFX_DEPLOY_PROJECT_DIR")"
  config_after="$(config_fingerprint)"

  local code_changed=0 config_changed=0
  [ "$state_code" = "$code_after" ] || code_changed=1
  [ "$state_config" = "$config_after" ] || config_changed=1

  # 指纹只是「期望状态」；宿主机重启等情况下容器可能已 Exited/被删而指纹未变，
  # 此时仍须拉起容器，不能被「无变动，跳过」短路（不 rebuild，直接复用现有镜像）。
  local container_running=0
  if docker ps --format '{{.Names}}' | grep -qx "$DFX_DEPLOY_CONTAINER"; then
    container_running=1
  fi

  if [ "$code_changed" -eq 0 ] && [ "$config_changed" -eq 0 ]; then
    if [ "$container_running" -eq 1 ]; then
      log "无变动，跳过"
      return 0
    fi
    log "无变动但容器 $DFX_DEPLOY_CONTAINER 未运行 -> 用现有镜像拉起（不 rebuild）"
    replace_container
    verify
    log "完成"
    return 0
  fi

  if [ "$code_changed" -eq 1 ]; then
    log "代码变动 -> rebuild + 替换容器（配置变更一并生效）"
    rebuild
    replace_container
  else
    log "仅 .env / cron 变动 -> 不 rebuild"
    reload_config
  fi

  save_state "$code_after" "$config_after"
  verify
  log "完成"
}

main "$@"
