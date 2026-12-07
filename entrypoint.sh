#!/bin/sh
# 容器启动流程：等待数据库 -> 迁移 -> 收集静态文件 -> 初始化工作人员账号 -> 启动服务
set -e

python - <<'PY'
import os, socket, sys, time

host = os.environ.get('POSTGRES_HOST')
if not host:
    sys.exit(0)  # 未配置 PostgreSQL（本地 sqlite 调试）时跳过等待
port = int(os.environ.get('POSTGRES_PORT', '5432'))
for i in range(60):
    try:
        with socket.create_connection((host, port), timeout=2):
            print(f'数据库 {host}:{port} 已就绪', flush=True)
            sys.exit(0)
    except OSError:
        time.sleep(1)
print(f'等待数据库 {host}:{port} 超时（60秒）', file=sys.stderr, flush=True)
sys.exit(1)
PY

python manage.py migrate --noinput
python manage.py collectstatic --noinput --clear
python manage.py init_staff

exec "$@"
