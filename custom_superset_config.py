# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

# Simple Superset Configuration for local development with /insights prefix

import os
import logging
from superset.config import *

# ========================
# STAGING ENVIRONMENT VARS
# ========================
os.environ.update({
    'PYTHONUNBUFFERED': '1',
    'COMPOSE_PROJECT_NAME': 'superset',
    'DEV_MODE': 'false',
    'DATABASE_DB': 'insights',
    'DATABASE_HOST': '127.0.0.1',
    'DATABASE_USER': 'insights',
    'DATABASE_PORT': '8003',
    'DATABASE_DIALECT': 'postgresql',
    'REDIS_HOST': 'localhost',
    'REDIS_PORT': '6379',
    'SUPERSET_BASE_URL': 'http://localhost:9000',
    'SUPERSET_APP_ROOT': '/insights',  # Enable URL prefix middleware
    'PYTHONPATH': '/app/pythonpath:/app/docker/pythonpath_dev',
    'FLASK_DEBUG': 'false',
    'SUPERSET_ENV': 'integration',
    'SUPERSET_LOAD_EXAMPLES': 'yes',
    'CYPRESS_CONFIG': 'true',
    'SUPERSET_PORT': '8088',
    'ENABLE_PLAYWRIGHT': 'false',
    'PUPPETEER_SKIP_CHROMIUM_DOWNLOAD': 'true',
    'BUILD_SUPERSET_FRONTEND_IN_DOCKER': 'false',
    'SUPERSET_LOG_LEVEL': 'info',
    'SUPERSET_GUEST_TOKEN_JWT_EXP_SECONDS': '43200',
    'ALLOWED_ORIGINS': 'https://insights.314ecorp.tech,https://.*\\.okjeeves\\.tech',
})

# ========================
# URL PREFIX CONFIGURATION
# ========================
APPLICATION_ROOT = "/insights"
STATIC_ASSETS_PREFIX = "/insights"
WTF_CSRF_TIME_LIMIT = None
ENABLE_PROXY_FIX= True

# CRITICAL: Set static URL path - Flask will automatically prepend APPLICATION_ROOT
STATIC_URL_PATH = "/static"

# Flask URL prefix configuration
WEBSERVER_ADDRESS = "0.0.0.0"
WEBSERVER_PORT = 8088

# Frontend needs to know about the URL prefix
SUPERSET_WEBSERVER_ADDRESS = "0.0.0.0"
SUPERSET_WEBSERVER_PORT = 8088
SUPERSET_WEBSERVER_PROTOCOL = "http"

# Force Flask to be aware of the URL prefix for all URL generation
SEND_FILE_MAX_AGE_DEFAULT = 31536000
URL_SCHEME = 'http'

# ========================
# DATABASE CONFIGURATION
# ========================
DATABASE_DIALECT = os.getenv("DATABASE_DIALECT")
DATABASE_USER = os.getenv("DATABASE_USER")
DATABASE_PASSWORD = os.getenv("DATABASE_PASSWORD")
DATABASE_HOST = os.getenv("DATABASE_HOST")
DATABASE_PORT = os.getenv("DATABASE_PORT")
DATABASE_DB = os.getenv("DATABASE_DB")

# Override the SQLAlchemy database URI
if DATABASE_PASSWORD:
    SQLALCHEMY_DATABASE_URI = (
        f"{DATABASE_DIALECT}://"
        f"{DATABASE_USER}:{DATABASE_PASSWORD}@"
        f"{DATABASE_HOST}:{DATABASE_PORT}/{DATABASE_DB}"
        "?sslmode=disable&connect_timeout=30"
    )
    
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 3600,
        "connect_args": {
            "connect_timeout": 30,
            "sslmode": "disable"
        }
    }

# ========================
# REDIS CONFIGURATION
# ========================
REDIS_HOST = os.getenv("REDIS_HOST")
REDIS_PORT = os.getenv("REDIS_PORT")

CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 600,
    "CACHE_KEY_PREFIX": "superset_local_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}
DATA_CACHE_CONFIG = CACHE_CONFIG

# ========================
# SPA MODE CONFIGURATION
# ========================
# CRITICAL: Enable SPA mode to get the modern React interface
SPA_MODE = True
ENABLE_SPA_MODE = True

# ========================
# IFRAME EMBEDDING CONFIG
# ========================
# Enhanced feature flags for iframe embedding with drill-to-detail
FEATURE_FLAGS = {
    # CRITICAL: Enable SPA mode in feature flags
    "SPA_MODE": True,
    "ENABLE_REACT_CRUD_VIEWS": True,
    
    # Core embedding features
    "EMBEDDED_SUPERSET": True,
    "EMBEDDABLE_CHARTS": True,
    "DASHBOARD_NATIVE_FILTERS": True,
    "GLOBAL_ASYNC_QUERIES": False,  # Disable temporarily to test basic functionality
    "ENABLE_TEMPLATE_PROCESSING": True,
    
    # Drill-to-detail and interaction features
    "DRILL_TO_DETAIL": True,
    "DRILL_BY": True,
    "DASHBOARD_CROSS_FILTERS": True,
    "HORIZONTAL_FILTER_BAR": True,
    "DASHBOARD_RBAC": True,
    
    # Chart interaction features for drill-down
    "CHART_PLUGINS_EXPERIMENTAL": True,
    "ENABLE_EXPLORE_DRAG_AND_DROP": True,
    "ENABLE_ADVANCED_DATA_TYPES": True,
    
    # Modal and popup features for drill-to-detail
    "ENABLE_JAVASCRIPT_CONTROLS": True,
    "ALERT_REPORTS": False,  # Disable email alerts in iframe
    
    # UI features (some disabled for cleaner iframe)
    "DISABLE_SHARE_CHART": True,   # Hide share buttons
    "DISABLE_EDIT_CHART": False,   # Allow editing for drill-to-detail
    "THUMBNAILS": False,           # Disable to avoid database issues
    "OMNIBAR": False,              # Disable global search in iframe
    
    # Disable analytics tracking that causes external redirects
    "SCARF_ANALYTICS": False,
}

# CORS for iframe embedding
ENABLE_CORS = True
CORS_OPTIONS = {
    'supports_credentials': True,
    'allow_headers': [
        'X-CSRFToken', 'Content-Type', 'Origin', 'X-Requested-With', 'Accept',
        'Authorization', 'Cache-Control'
    ],
    'resources': {
        '/api/*': {'origins': ['http://localhost:8088', 'http://localhost:9000', 'https://insights.314ecorp.tech', r'https://.*\.okjeeves\.tech']},
        '/superset/*': {'origins': ['http://localhost:8088', 'http://localhost:9000', 'https://insights.314ecorp.tech', r'https://.*\.okjeeves\.tech']},
        '/insights/*': {'origins': ['http://localhost:8088', 'http://localhost:9000', 'https://insights.314ecorp.tech', r'https://.*\.okjeeves\.tech']},
    }
}

# Security headers for iframe embedding - Allow framing from allowed origins
HTTP_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-XSS-Protection': '1; mode=block',
    # Note: X-Frame-Options removed to allow iframe embedding
    # Security handled by CORS configuration above
}

# ========================
# DRILL-TO-DETAIL CONFIG
# ========================
# Enable drill-to-detail functionality in iframe
DRILL_TO_DETAIL_TIME_RANGE = "P1W"  # Default time range for drill-down
DRILL_TO_DETAIL_LIMIT = 10000       # Maximum rows for drill-to-detail

# Chart interaction settings
SUPERSET_WEBSERVER_TIMEOUT = 300    # Longer timeout for drill operations
SQLLAB_TIMEOUT = 300                # SQL execution timeout for drill queries
SQLLAB_ASYNC_TIME_LIMIT_SEC = 300   # Async query timeout

# Enable modal popups for drill-to-detail (works in iframe)
ENABLE_JAVASCRIPT_CONTROLS = True
PREVENT_UNSAFE_DB_CONNECTIONS = False  # Allow drill queries

# Custom drill-to-detail modal configuration
DRILL_TO_DETAIL_MODAL_CONFIG = {
    "max_rows": 1000,
    "enable_download": True,
    "enable_export": True,
    "show_sql": False,  # Hide SQL in iframe for security
}

# Disable Talisman for iframe embedding
TALISMAN_ENABLED = False

# Disable Content Security Policy warning
CONTENT_SECURITY_POLICY_WARNING = False

# ========================
# AUTH & SECURITY
# ========================
# CRITICAL: Use the EXACT same key as production for ALL authentication
PRODUCTION_SECRET_KEY = "nR7$kL2p%fG8mQ4tZw1H"  # Original 20-char production key

# MUST use the exact same SECRET_KEY as production for existing users to login
SECRET_KEY = PRODUCTION_SECRET_KEY

# For JWT tokens that require 32+ bytes, we'll disable async queries temporarily
# to avoid breaking existing authentication with the production key

# Custom encrypted field adapter using the staging decryption key
from superset.utils.encrypt import AbstractEncryptedFieldAdapter, EncryptedType
from typing import Any, Optional
from sqlalchemy import TypeDecorator

class ProductionDecryptionAdapter(AbstractEncryptedFieldAdapter):
    def create(
        self,
        app_config: Optional[dict[str, Any]],
        *args: list[Any],
        **kwargs: Optional[dict[str, Any]],
    ) -> TypeDecorator:
        # CRITICAL: Use the same encryption key as production
        # This ensures existing users and encrypted data can be decrypted
        return EncryptedType(*args, PRODUCTION_SECRET_KEY, **kwargs)

# Use our custom adapter for encrypted fields
SQLALCHEMY_ENCRYPTED_FIELD_TYPE_ADAPTER = ProductionDecryptionAdapter
# Use the same secret key for all JWT operations to maintain compatibility
GLOBAL_ASYNC_QUERIES_JWT_SECRET = SECRET_KEY

# Frontend configuration - ensure the frontend knows about URL prefix
def bootstrap_overrides(bootstrap_data):
    """Add URL prefix information to bootstrap data"""
    import os
    from flask import request
    
    # Critical: Set the APPLICATION_ROOT so frontend knows to use /insights prefix
    bootstrap_data["conf"]["APPLICATION_ROOT"] = "/insights"
    
    # Ensure the frontend knows the correct server config
    bootstrap_data["conf"]["WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["WEBSERVER_PORT"] = 8088
    
    # Set the full server URL with prefix for API calls
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PORT"] = 8088
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PROTOCOL"] = "http"
    
    # This is the key setting that tells frontend to prepend /insights to API calls
    bootstrap_data["conf"]["SERVER_ROOT"] = "/insights"
    bootstrap_data["conf"]["API_BASE_URL"] = "/insights/api/v1/"
    
    # CRITICAL: Dynamic host detection for production compatibility
    try:
        # Get the current request host if available
        if request:
            current_host = request.host
            protocol = "https" if request.is_secure else "http"
        else:
            # Fallback for local development
            current_host = "localhost:8088"
            protocol = "http"
    except:
        # Safe fallback when no request context
        current_host = "localhost:8088"
        protocol = "http"
    
    # Critical: Add SupersetClient configuration with dynamic host
    bootstrap_data["conf"]["SUPERSET_CLIENT_CONFIG"] = {
        "protocol": f"{protocol}:",
        "host": current_host,
        "baseURL": "/insights"
    }
    
    # Additional fixes for dashboard loading - ensure feature flags are properly set
    if "common" in bootstrap_data:
        # Copy feature flags from common to conf for frontend access
        feature_flags = bootstrap_data["common"].get("feature_flags", {})
        bootstrap_data["conf"]["FEATURE_FLAGS"] = feature_flags.copy()
        
        # Ensure critical SPA mode flags are enabled
        bootstrap_data["conf"]["FEATURE_FLAGS"]["SPA_MODE"] = True
        bootstrap_data["conf"]["FEATURE_FLAGS"]["ENABLE_REACT_CRUD_VIEWS"] = True
    
    return bootstrap_data

COMMON_BOOTSTRAP_OVERRIDES_FUNC = bootstrap_overrides

# Guest token configuration for iframe
PUBLIC_ROLE_LIKE_GAMMA = True
GUEST_ROLE_NAME = "Public"
GUEST_TOKEN_JWT_SECRET = SECRET_KEY
GUEST_TOKEN_JWT_ALGO = "HS256"
GUEST_TOKEN_HEADER_NAME = "X-GuestToken"
GUEST_TOKEN_JWT_EXP_SECONDS = int(os.getenv("SUPERSET_GUEST_TOKEN_JWT_EXP_SECONDS", "43200"))

# Basic auth settings
AUTH_USER_REGISTRATION = False
AUTH_USER_REGISTRATION_ROLE = "Public"

# CSRF settings
WTF_CSRF_ENABLED = True
WTF_CSRF_SSL_STRICT = False

# Session configuration to prevent stale user loading issues
PERMANENT_SESSION_LIFETIME = 1800  # 30 minutes
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = False  # Set to True in production with HTTPS
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_PATH = '/insights'  # Ensure cookies are scoped to URL prefix

# Fix Flask-Login user loader to handle None users gracefully
def user_loader_callback(user_id):
    """Custom user loader that handles None users gracefully"""
    try:
        from superset import db
        from superset.models import core
        user = db.session.query(core.User).get(user_id)
        return user if user and user.is_active else None
    except Exception:
        return None

# Flask-AppBuilder URL prefix handling - ensure proper redirect behavior
# CRITICAL: Configure Flask-AppBuilder for SPA mode
SILENCE_FAB = False  # Silence Flask-AppBuilder warnings
FAB_ADD_SECURITY_VIEWS = True  # Keep security views for authentication
FAB_ADD_SECURITY_PERMISSION_VIEW = False
FAB_ADD_SECURITY_PERMISSION_VIEWS_VIEW = False 
FAB_ADD_SECURITY_VIEW_MENU_VIEW = False

# Critical Flask configuration to force URL prefix in all URL generation
PREFERRED_URL_SCHEME = 'http'
SERVER_NAME = None  # Don't set server name to avoid absolute URL generation
USE_X_SENDFILE = False

# Flask-AppBuilder base template and URL generation
# Use default FAB template for login, SPA template for main app
FAB_STATIC_FOLDER = '../superset/static/appbuilder'  
FAB_STATIC_URL_PATH = '/appbuilder'

# Force all authentication views to use SPA mode
FAB_AUTH_LIMITED_REG = False
FAB_AUTH_TYPE = 1  # Database authentication
FAB_ADD_SECURITY_VIEWS = True
FAB_SECURITY_MANAGER_CLASS = 'superset.security.SupersetSecurityManager'

# ========================
# LOGGING
# ========================
LOG_LEVEL = "INFO"
ENABLE_TIME_ROTATE = True

# Suppress common development warnings
logging.getLogger('sqlalchemy_utils.types.encrypted').setLevel(logging.WARNING)

# ========================
# DATABASE ENGINE SUPPORT  
# ========================
# Available database connectors (install extras as needed):
# 
# StarRocks: pip install "apache-superset[starrocks]" 
#   - Uses starrocks>=1.0.0, <1.1.0 for SQLAlchemy 1.4 compatibility
#   - Connects via MySQL protocol with StarRocks-specific optimizations
#
# Apache Hive/Spark: pip install "apache-superset[spark]"  
#   - Uses PyHive with thrift protocol
#   - Includes SASL authentication support
#
# Other supported databases: postgresql, mysql, sqlite, bigquery, snowflake, 
# redshift, clickhouse, presto, trino, databricks, and many more
#
# Note: Some database drivers may show warnings during startup but will work correctly

print("✅ Simple Superset config loaded:")
print(f"   - URL prefix: {APPLICATION_ROOT}")
print(f"   - Database: {DATABASE_HOST}:{DATABASE_PORT}/{DATABASE_DB}")
print(f"   - Redis: {REDIS_HOST}:{REDIS_PORT}")
print(f"   - Ready for iframe embedding with /insights prefix!")
