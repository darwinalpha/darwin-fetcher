#!/usr/bin/env bash
# scripts/utils/build_run.sh
#
# 宿主机一键更新 darwin-fetcher：
#   git pull -> 检测受控文件变动 -> rebuild image -> 替换容器 -> 验证
#
# 用法：
#   bash scripts/utils/build_run.sh           # 执行完整更新
#   bash scripts/utils/build_run.sh --check   # 只比对指纹，不 pull / 不 build
#
# 设计要点：
#   1. 指纹覆盖 src/ scripts/ cron/ docker/Dockerfile pyproject.toml uv.lock .env
#      —— 代码走 COPY 进镜像，任何相关文件变化都必须 rebuild 才能生效
#   2. .env 与 crontab 虽是 mount，本脚本仍执行完整 rebuild + 替换容器，
#      保证 --env-file 注入与 crontab 装载都拿到最新文件
#   3. 指纹状态文件放在仓库外，不污染 git 工作树
#   4. 路径 / 镜像名全部走环境变量，配置和代码分离，便于多机部署
#
# 可用环境变量（覆盖下方默认值）：
#   DFX_DEPLOY_PROJECT_DIR / DFX_DEPLOY_IMAGE / DFX_DEPLOY_CONTAINER
#   DFX_DEPLOY_ENV_FILE / DFX_DEPLOY_DATA_DIR / DFX_DEPLOY_LOG_DIR
#   DFX_DEPLOY_CRON_LOG_DIR / DFX_DEPLOY_CRON_DIR / DFX_DEPLOY_STATE
#   DFX_DEPLOY_STOP_TIMEOUT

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
# ================================================

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

# 受控文件的内容指纹。git HEAD 覆盖已提交的源码变化，文件 hash 覆盖本地
# 改动的 .env / crontab（二者不在同一次提交里，且 .env 被 gitignore）。
fingerprint() {
  local dir="$1"
  (
    cd "$dir"
    {
      printf 'IMAGE=%s\n' "$DFX_DEPLOY_IMAGE"
      git rev-parse HEAD 2>/dev/null || printf 'no-git\n'
      find src scripts cron -type f \
        ! -name '*.pyc' ! -name '*.pyo' ! -path '*/__pycache__/*' -print0 2>/dev/null \
        | sort -z | xargs -0 -r sha256sum
      for f in docker/Dockerfile pyproject.toml uv.lock .env; do
        [ -f "$f" ] && sha256sum "$f"
      done
    } | sha256sum | cut -d' ' -f1
  )
}

preflight() {
  command -v docker >/dev/null || die "docker 命令不可用"
  command -v git >/dev/null || die "git 命令不可用"
  [ -d "$DFX_DEPLOY_PROJECT_DIR/.git" ] || die "不是 git 仓库: $DFX_DEPLOY_PROJECT_DIR"
  [ -f "$DFX_DEPLOY_ENV_FILE" ] || die "缺少 .env: $DFX_DEPLOY_ENV_FILE"
  [ -f "$DFX_DEPLOY_PROJECT_DIR/docker/Dockerfile" ] || die "缺少 docker/Dockerfile"
  mkdir -p "$DFX_DEPLOY_DATA_DIR" "$DFX_DEPLOY_LOG_DIR" "$DFX_DEPLOY_CRON_LOG_DIR"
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
  log "starting $name ..."
  docker run -d \
    --name "$name" \
    --env-file "$DFX_DEPLOY_ENV_FILE" \
    -v "$DFX_DEPLOY_ENV_FILE:/opt/darwin/.env:ro" \
    -v "$DFX_DEPLOY_DATA_DIR:/opt/darwin/data" \
    -v "$DFX_DEPLOY_LOG_DIR:/opt/darwin/run/logs" \
    -v "$DFX_DEPLOY_CRON_LOG_DIR:/opt/darwin/run/cron" \
    -v "$DFX_DEPLOY_CRON_DIR:/opt/darwin/cron:ro" \
    "$DFX_DEPLOY_IMAGE" >/dev/null || die "docker run 失败"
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
  local before after
  before="$(fingerprint "$DFX_DEPLOY_PROJECT_DIR")"

  if [ "$check_only" -eq 1 ]; then
    log "[check] 当前指纹: $before"
    if [ -f "$DFX_DEPLOY_STATE" ]; then
      log "[check] 上次部署: $(cat "$DFX_DEPLOY_STATE")"
    else
      log "[check] 无部署记录，首次运行会 rebuild"
    fi
    return 0
  fi

  do_pull
  after="$(fingerprint "$DFX_DEPLOY_PROJECT_DIR")"

  if [ "$before" = "$after" ] && [ -f "$DFX_DEPLOY_STATE" ] &&
     [ "$(cat "$DFX_DEPLOY_STATE")" = "$before" ]; then
    log "无变动，跳过 rebuild"
    return 0
  fi

  log "检测到变动，开始 rebuild ..."
  rebuild
  replace_container
  printf '%s\n' "$after" > "$DFX_DEPLOY_STATE"
  verify
  log "完成"
}

main "$@"
