"""
扫码签到系统 —— Django 配置。

环境变量约定见 .env.example。生产环境通过 Docker Compose 注入。
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


# ---------------------------------------------------------------------------
# 基础安全配置
# ---------------------------------------------------------------------------
DEBUG = env_bool('DJANGO_DEBUG', default=False)

_secret = os.environ.get('DJANGO_SECRET_KEY')
if _secret:
    SECRET_KEY = _secret
elif DEBUG:
    SECRET_KEY = 'django-insecure-local-dev-key-not-for-production'
else:
    raise ImproperlyConfigured('生产环境必须通过 DJANGO_SECRET_KEY 环境变量设置密钥')

_hosts = os.environ.get('ALLOWED_HOSTS', '')
if _hosts.strip():
    ALLOWED_HOSTS = [h.strip() for h in _hosts.split(',') if h.strip()]
elif DEBUG:
    ALLOWED_HOSTS = ['*']
else:
    ALLOWED_HOSTS = ['localhost', '127.0.0.1']

# HTTPS 相关（启用 nginx TLS 后设 COOKIE_SECURE=1）
if env_bool('COOKIE_SECURE', default=False):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# ---------------------------------------------------------------------------
# 应用
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    'django.contrib.contenttypes',
    'django.contrib.auth',
    'django.contrib.sessions',
    'django.contrib.staticfiles',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'checkin_system.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
            ],
        },
    },
]

WSGI_APPLICATION = 'checkin_system.wsgi.application'

# ---------------------------------------------------------------------------
# 数据库：容器内使用 PostgreSQL 17；未配置时回退 sqlite 仅限本机调试
# ---------------------------------------------------------------------------
if os.environ.get('POSTGRES_DB'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ['POSTGRES_DB'],
            'USER': os.environ.get('POSTGRES_USER', 'django'),
            'PASSWORD': os.environ.get('POSTGRES_PASSWORD', ''),
            'HOST': os.environ.get('POSTGRES_HOST', 'db'),
            'PORT': os.environ.get('POSTGRES_PORT', '5432'),
            'CONN_MAX_AGE': 60,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

# ---------------------------------------------------------------------------
# 登录会话
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
     'OPTIONS': {'min_length': 8}},
]

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/checkin/'
LOGOUT_REDIRECT_URL = '/login/'

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_AGE = 12 * 60 * 60  # 检票会话 12 小时
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_HTTPONLY = False  # 检票页 JS 需读取 csrftoken 以附带请求头

# ---------------------------------------------------------------------------
# 国际化与时区：签到时间以服务器时间为准，展示为东八区
# ---------------------------------------------------------------------------
LANGUAGE_CODE = 'zh-hans'
TIME_ZONE = 'Asia/Shanghai'
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# 静态资源：本地托管（Docker 内 collectstatic 到卷，由 nginx 直接提供）
# ---------------------------------------------------------------------------
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = Path(os.environ.get('STATIC_ROOT', BASE_DIR / 'staticfiles'))

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# 请求体上限（检票请求只有几百字节）
DATA_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024  # 名单页 Excel 上传上限 2MB（核验接口仅几百字节不受影响）

# ---------------------------------------------------------------------------
# 业务规则：学号/票号字段约束（前后端共用同一套规则，见 core.validators 与页面模板）
# 如实际名单需要不同长度或字符集，只改这里。
# ---------------------------------------------------------------------------
FIELD_RULES = {
    'name': {
        'label': '姓名',
        'max_length': 32,
        'pattern': r'[^\r\n]+',
        'title': '不能包含换行，最长32个字符',
    },
    'student_no': {
        'label': '学号',
        'max_length': 32,
        'pattern': r'[0-9A-Za-z_\-]+',
        'title': '仅限数字、英文字母、下划线、连字符，区分大小写，保留前导零',
    },
    'ticket_no': {
        'label': '票号',
        'max_length': 32,
        'pattern': r'[0-9A-Za-z_\-]+',
        'title': '仅限数字、英文字母、下划线、连字符，区分大小写，保留前导零',
    },
}

# 检票二维码原文最大长度（字节）
QR_PAYLOAD_MAX_LENGTH = 512

# ---------------------------------------------------------------------------
# 日志：输出到标准输出，由 Docker 收集并限制大小
# ---------------------------------------------------------------------------
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'std': {'format': '%(asctime)s %(levelname)s %(name)s %(message)s'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'std'},
    },
    'root': {
        'handlers': ['console'],
        'level': os.environ.get('LOG_LEVEL', 'INFO'),
    },
    'loggers': {
        'django.request': {'level': 'WARNING', 'propagate': True},
    },
}
