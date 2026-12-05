import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or secrets.token_urlsafe(50)
DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "django.contrib.messages",
    "app",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
STATIC_URL = "static/"
MEDIA_ROOT = BASE_DIR / "uploaded_policies"
MEDIA_URL = "/uploaded_policies/"
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_POLICY_VECTOR_STORE_ID = os.environ.get("OPENAI_POLICY_VECTOR_STORE_ID", "vs_6ad2f9a5bd448191a8e4bf757928e6e8")
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
DATABASES = {
    "default": {
        "ENGINE": "mssql",
        "NAME": "AppSecAssessor",
        "HOST": r".\SQLEXPRESS",
        "USER": "appadmin",
        "PASSWORD": "SuperFun!",
        "OPTIONS": {
            "driver": "ODBC Driver 18 for SQL Server",
            # Local SQL Server Express normally uses a self-signed certificate.
            "extra_params": "Encrypt=yes;TrustServerCertificate=yes",
            "connection_timeout": 5,
            "connection_retries": 0,
        },
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
OPENAI_ASSESSMENT_MODEL = os.environ.get("OPENAI_ASSESSMENT_MODEL", "gpt-6.1-terra")
ASSESSMENT_POLL_SECONDS = 15
ASSESSMENT_SCORING_METHODOLOGY = os.environ.get("ASSESSMENT_SCORING_METHODOLOGY", "")
TIME_ZONE = "America/New_York"
USE_TZ = True
