# darwin-fetcher 开发/常驻调度镜像
# build: docker build -f docker/Dockerfile -t darwin-fetcher:dev .
# run:   docker run -d --name darwin-fetcher \
#          --env-file /data/work/darwin-fetcher/.env \
#          -v /data/work/darwin-fetcher/.env:/opt/darwin/.env:ro \
#          -v /data/data:/opt/darwin/data \
#          -v /data/logs:/opt/darwin/run/logs \
#          -v /data/logs/cron:/opt/darwin/var/log \
#          -v /data/work/darwin-fetcher/cron:/opt/darwin/cron:ro \
#          darwin-fetcher:dev
FROM python:3.12.10-slim

ARG DEBIAN_MIRROR=http://mirrors.tencent.com/debian
ARG DEBIAN_SECURITY_MIRROR=http://mirrors.tencent.com/debian-security

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONSAFEPATH=1 \
    VIRTUAL_ENV=/opt/darwin/.venv \
    PATH=/opt/darwin/.venv/bin:$PATH \
    PIP_INDEX_URL=https://mirrors.tencent.com/pypi/simple/ \
    PIP_TRUSTED_HOST=mirrors.tencent.com \
    TZ=Asia/Shanghai

# 系统依赖：jq(checkpoint/notify)、cron、supervisor；GNU date -d 由 Debian coreutils 提供
RUN rm -rf /etc/apt/sources.list /etc/apt/sources.list.d/* && \
    echo "deb ${DEBIAN_MIRROR} bookworm main contrib non-free non-free-firmware" > /etc/apt/sources.list && \
    echo "deb ${DEBIAN_SECURITY_MIRROR} bookworm-security main contrib non-free non-free-firmware" >> /etc/apt/sources.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        jq curl cron supervisor procps && \
    rm -rf /var/lib/apt/lists/*

RUN ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime && \
    echo "Asia/Shanghai" > /etc/timezone && \
    groupadd -g 1002 darwin && \
    useradd -m -u 1002 -g darwin -s /bin/bash darwin && \
    printf '%s\n' 'export PATH=/opt/darwin/.venv/bin:$PATH' >> /home/darwin/.bashrc && \
    mkdir -p /var/log/cron /var/log/supervisor && \
    chown -R darwin:darwin /var/log/cron /var/log/supervisor

# uv（仅用于 export 锁文件，版本对齐本机 0.13.13）
# 从 PyPI 安装，规避 ghcr.io 在国内网络不可达；pip 走 PIP_INDEX_URL 腾讯源
# VIRTUAL_ENV= 确保装到系统 Python（此时 .venv 尚未创建）
RUN VIRTUAL_ENV= python -m pip install --no-cache-dir uv==0.13.13 && \
    uv --version

WORKDIR /opt/darwin

# uv.lock 中 root project 为 editable="."，装 root project 需要 src/ 已就位
# 不用 uv sync --frozen：它按 lock 里 files.pythonhosted.org 的绝对 URL 直连下载，
# PIP_INDEX_URL 对它无效，国内 106MB 依赖要十几分钟。
# 改为 uv export 导出精确版本+hash（保持 lock 确定性），pip 认 PIP_INDEX_URL 走腾讯源。
# --no-emit-index-url：禁止 requirements 写死源地址，强制 pip 用环境变量里的腾讯源
# --no-emit-project：排除 root project，后面单独 pip install -e . 安装
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN python -m venv /opt/darwin/.venv && \
    uv export --frozen --no-dev --no-emit-project --no-emit-index-url \
        -o /tmp/requirements.txt && \
    /opt/darwin/.venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt && \
    /opt/darwin/.venv/bin/pip install --no-cache-dir --no-deps -e . && \
    rm -f /tmp/requirements.txt && \
    chown -R darwin:darwin /opt/darwin/.venv

# wheel 不含 scripts 编排层，必须单独拷入；cron 示例一并带上
COPY --chown=darwin:darwin scripts ./scripts
COPY --chown=darwin:darwin cron ./cron
# cron 示例把日志写到 /opt/darwin/var/log，需预先建好并给 darwin 用户写权限
# 另存一份默认 crontab 到挂载目录之外：host 挂 cron/ 时镜像内示例会被遮蔽，回退需用它
RUN mkdir -p /opt/darwin/data /opt/darwin/run /opt/darwin/var/log && \
    cp /opt/darwin/cron/fetch.cron.example /opt/darwin/fetch.cron.default && \
    chown -R darwin:darwin /opt/darwin/data /opt/darwin/run /opt/darwin/var/log

# supervisor：常驻 cron + crontab 热更新 watchdog
RUN printf '%s\n' \
    '[supervisord]' 'nodaemon=true' 'user=root' '' \
    '[program:cron]' 'command=/usr/sbin/cron -f' 'autostart=true' 'autorestart=true' \
    'user=root' 'stdout_logfile=/var/log/supervisor/cron-stdout.log' \
    'stderr_logfile=/var/log/supervisor/cron-stderr.log' \
    'environment=PYTHONUNBUFFERED=1,TZ=Asia/Shanghai,PATH=/opt/darwin/.venv/bin:/usr/local/bin:/usr/bin:/bin' '' \
    '[program:cron-watch]' 'command=/usr/local/bin/cron-watch.sh' 'autostart=true' 'autorestart=true' \
    'user=root' 'stdout_logfile=/var/log/supervisor/watch-stdout.log' \
    'stderr_logfile=/var/log/supervisor/watch-stderr.log' \
    > /etc/supervisor/conf.d/darwin.conf

# crontab 装载器：cron job 不继承容器 env，注入 PATH/SHELL/TZ 与 BASH_ENV 钩子
# WHY 抽成独立脚本：启动和 watchdog 共用同一份逻辑
# 不再把 token 明文写进 crontab：避免 inspect/日志泄露，且 .env 改动即时生效
RUN printf '%s\n' \
    '#!/bin/bash' 'set -e' \
    'CRON_FILE=/opt/darwin/cron/crontab' \
    '[ -f "$CRON_FILE" ] || CRON_FILE=/opt/darwin/fetch.cron.default' \
    '{' \
    '  echo "PATH=/opt/darwin/.venv/bin:/usr/local/bin:/usr/bin:/bin"' \
    '  echo "SHELL=/bin/bash"' \
    '  echo "TZ=Asia/Shanghai"' \
    '  echo "BASH_ENV=/usr/local/bin/dfx-cron-env.sh"' \
    '  cat "$CRON_FILE"' \
    '} | crontab -u darwin -' \
    'echo "[$(date +%FT%T)] crontab loaded from $CRON_FILE (env via BASH_ENV)"' \
    > /usr/local/bin/load-crontab.sh && chmod +x /usr/local/bin/load-crontab.sh

# BASH_ENV 钩子：cron 每次起 bash 都 source .env 并 export
# set -a => source 的变量自动 export；.env 是 mount，改完即时生效、无需 rebuild
# if 保护：.env 未 mount 时不报错；common.sh 的 load_env_file 作为兜底
# 约定：.env 必须是 KEY=value 格式、值内不含空格（与 dfx::load_env_file 一致）
RUN printf '%s\n' \
    '#!/bin/bash' \
    'if [ -f /opt/darwin/.env ]; then' \
    '  set -a' \
    '  . /opt/darwin/.env' \
    '  set +a' \
    'fi' \
    > /usr/local/bin/dfx-cron-env.sh && chmod +x /usr/local/bin/dfx-cron-env.sh

# watchdog：每 30s 比对挂载 crontab 的 sha256，变化即重载（幂等：内容不变不重装）
RUN printf '%s\n' \
    '#!/bin/bash' 'set -u' \
    'CRON_FILE=/opt/darwin/cron/crontab' \
    '[ -f "$CRON_FILE" ] || CRON_FILE=/opt/darwin/fetch.cron.default' \
    'LAST=""' \
    'while true; do' \
    '  NOW=$(sha256sum "$CRON_FILE" 2>/dev/null | cut -d" " -f1 || true)' \
    '  if [ -n "$NOW" ] && [ "$NOW" != "$LAST" ]; then' \
    '    /usr/local/bin/load-crontab.sh' \
    '    LAST="$NOW"' \
    '  fi' \
    '  sleep 30' \
    'done' \
    > /usr/local/bin/cron-watch.sh && chmod +x /usr/local/bin/cron-watch.sh

# 启动脚本：先装载一次 crontab 再拉起 supervisor（watchdog 由 supervisor 托管）
RUN printf '%s\n' \
    '#!/bin/bash' 'set -e' \
    'cd /opt/darwin' \
    '/usr/local/bin/load-crontab.sh' \
    'exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf' \
    > /usr/local/bin/start.sh && chmod +x /usr/local/bin/start.sh

CMD ["/usr/local/bin/start.sh"]
