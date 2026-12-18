# darwin-fetcher 开发/常驻调度镜像
# build: docker build -f docker/Dockerfile -t darwin-fetcher:dev .
# run:   docker run --env-file .env -v /data/data:/opt/darwin/data darwin-fetcher:dev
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
    mkdir -p /var/log/cron /var/log/supervisor && \
    chown -R darwin:darwin /var/log/cron /var/log/supervisor

# uv（替代 pip 安装依赖，版本对齐本机 0.13.13）
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /usr/local/bin/

WORKDIR /opt/darwin

# uv.lock 中 root project 为 editable="."，uv sync 需要 src/ 已就位才能构建安装
# --frozen 严格按 uv.lock；--no-dev 不装开发组
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev && \
    chown -R darwin:darwin /opt/darwin/.venv

# wheel 不含 scripts 编排层，必须单独拷入；cron 示例一并带上
COPY --chown=darwin:darwin scripts ./scripts
COPY --chown=darwin:darwin cron ./cron
# cron 示例把日志写到 /opt/darwin/var/log，需预先建好并给 darwin 用户写权限
RUN mkdir -p /opt/darwin/data /opt/darwin/run /opt/darwin/var/log && \
    chown -R darwin:darwin /opt/darwin/data /opt/darwin/run /opt/darwin/var/log

# supervisor：常驻 cron（对齐参考 darwin.conf）
RUN printf '%s\n' \
    '[supervisord]' 'nodaemon=true' 'user=root' '' \
    '[program:cron]' 'command=/usr/sbin/cron -f' 'autostart=true' 'autorestart=true' \
    'user=root' 'stdout_logfile=/var/log/supervisor/cron-stdout.log' \
    'stderr_logfile=/var/log/supervisor/cron-stderr.log' \
    'environment=PYTHONUNBUFFERED=1,TZ=Asia/Shanghai,PATH=/opt/darwin/.venv/bin:/usr/local/bin:/usr/bin:/bin' \
    > /etc/supervisor/conf.d/darwin.conf

# 启动脚本内联生成：加载 crontab + 拉起 supervisor
# cron job 不继承容器 env，故把 PATH/SHELL/TZ 与 token 作为 VAR=value 行注入 crontab 顶部
RUN printf '%s\n' \
    '#!/bin/bash' 'set -e' \
    'cd /opt/darwin' \
    'CRON_FILE=/opt/darwin/cron/crontab' \
    '[ -f "$CRON_FILE" ] || CRON_FILE=/opt/darwin/cron/fetch.cron.example' \
    '{' \
    '  echo "PATH=/opt/darwin/.venv/bin:/usr/local/bin:/usr/bin:/bin"' \
    '  echo "SHELL=/bin/bash"' \
    '  echo "TZ=Asia/Shanghai"' \
    '  env | grep -E "^(TUSHARE_TOKEN|TICKFLOW_TOKEN|FTSHARE_API_KEY|FTSHARE_API_KEYS|FINZDATA_API_KEY|MASSIVE_API_KEY|ZZSHARE_TOKEN|THS_TOKEN|TUFILE_DATA_DIR|DFX_DATA_DIR|DFX_RUN_DIR|DFX_LOG_LEVEL)=" || true' \
    '  cat "$CRON_FILE"' \
    '} | crontab -u darwin -' \
    'echo "crontab loaded from $CRON_FILE"' \
    'exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf' \
    > /usr/local/bin/start.sh && chmod +x /usr/local/bin/start.sh

CMD ["/usr/local/bin/start.sh"]
