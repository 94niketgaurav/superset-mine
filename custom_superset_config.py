from superset.config import *
import logging
import os
# Enable debug logging for URL routing
logging.basicConfig(level=logging.DEBUG)

# Flask app initialization hook for request logging
def FLASK_APP_MUTATOR(app):
    """Mutator function to add request logging and URL fixing"""
    
    @app.after_request
    def fix_redirects_preserve_insights(response):
        """Ensure ALL redirects preserve /insights prefix"""
        from flask import request
        
        if response.status_code in [301, 302, 303, 307, 308]:
            location = response.headers.get('Location', '')
            original_location = location
            
            # Fix relative URLs that are missing /insights
            if location.startswith('/') and not location.startswith('/insights'):
                # Add /insights prefix
                location = '/insights' + location
                response.headers['Location'] = location
                print(f'🔧 Fixed redirect: {original_location} → {location}')
            
            # Fix double prefix
            if '/insights/insights/' in location:
                location = location.replace('/insights/insights/', '/insights/')
                response.headers['Location'] = location
                print(f'🔧 Fixed double prefix: {original_location} → {location}')
            
            # Log the final URL
            print(f'📍 Redirect: {response.status_code} → {location}')
        
        return response
    
    return app

# Flask needs to know it's under /insights for proper URL generation
APPLICATION_ROOT = "/insights"
STATIC_ASSETS_PREFIX = ""
WTF_CSRF_TIME_LIMIT = None
ENABLE_PROXY_FIX= True
SUPERSET_SECRET_KEY=os.getenv("SUPERSET_SECRET_KEY")
PRODUCTION_SECRET_KEY=os.getenv("PRODUCTION_SECRET_KEY")
# CRITICAL: Set static URL path - Flask will automatically prepend APPLICATION_ROOT
STATIC_URL_PATH = "/static"
SUPERSET_APP_ROOT= os.getenv("SUPERSET_APP_ROOT", "/")
ASSET_BASE_URL=os.getenv("ASSET_BASE_URL", "")
# Flask URL prefix configuration
WEBSERVER_ADDRESS = "0.0.0.0"
WEBSERVER_PORT = 8088

# KVRocks Redis cache configuration
CACHE_CONFIG = {
    'CACHE_TYPE': 'RedisCache',
    'CACHE_DEFAULT_TIMEOUT': 86400,  # 24 hours (was 300 = 5 minutes)
    'CACHE_KEY_PREFIX': 'superset_',
    'CACHE_REDIS_HOST': os.getenv('REDIS_HOST', 'localhost'),
    'CACHE_REDIS_PORT': int(os.getenv('REDIS_PORT', '6379')),
}

# Only add password if it's set in environment variables
redis_password = os.getenv('REDIS_PASSWORD')
if redis_password:
    CACHE_CONFIG['CACHE_REDIS_PASSWORD'] = redis_password

# Only add DB number if it's set in environment variables (KVRocks might not use this)
redis_db = os.getenv('REDIS_DB')
if redis_db:
    CACHE_CONFIG['CACHE_REDIS_DB'] = int(redis_db)

# Additional cache configs for different cache types
DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
DATA_CACHE_CONFIG['CACHE_DEFAULT_TIMEOUT'] = 86400  # 24 hours for data

EXPLORE_FORM_DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
EXPLORE_FORM_DATA_CACHE_CONFIG['CACHE_DEFAULT_TIMEOUT'] = 86400  # 24 hours for form data

FILTER_STATE_CACHE_CONFIG = CACHE_CONFIG.copy()
FILTER_STATE_CACHE_CONFIG['CACHE_DEFAULT_TIMEOUT'] = 86400  # 24 hours for filter state

# ========================
# NATIVE FILTERS OPTIMIZATION
# ========================
# Speed up filter loading with aggressive caching
NATIVE_FILTER_DEFAULT_ROW_LIMIT = 1000  # Limit filter value options
DASHBOARD_NATIVE_FILTERS_SET_OVERFLOW_TO_SCROLLBAR = True  # Better UX for many filters

# Frontend needs to know about the URL prefix
SUPERSET_WEBSERVER_ADDRESS = "0.0.0.0"
SUPERSET_WEBSERVER_PORT = 8088
SUPERSET_WEBSERVER_PROTOCOL = "http"

# Force Flask to be aware of the URL prefix for all URL generation
SEND_FILE_MAX_AGE_DEFAULT = 0  # Disable caching for development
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
if DATABASE_PASSWORD and DATABASE_PORT and DATABASE_HOST:
    SQLALCHEMY_DATABASE_URI = (
        f"{DATABASE_DIALECT}://"
        f"{DATABASE_USER}:{DATABASE_PASSWORD}@"
        f"{DATABASE_HOST}:{DATABASE_PORT}/{DATABASE_DB}"
        "?sslmode=disable&connect_timeout=120"
    )
    
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 7200,  # Increased from 3600 to 7200 seconds (2 hours)
        "pool_timeout": 120,   # Connection pool timeout
        "pool_size": 20,       # Increased pool size for better performance
        "max_overflow": 30,    # Allow more overflow connections
        "connect_args": {
            "connect_timeout": 600,  # Increased from 30 to 120 seconds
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
    "CACHE_DEFAULT_TIMEOUT": 3600,  # Increased from 600 to 3600 seconds (1 hour)
    "CACHE_KEY_PREFIX": "superset_local_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}
DATA_CACHE_CONFIG = CACHE_CONFIG

# ========================
# CHART DATA PERFORMANCE - AGGRESSIVE CACHING
# ========================
# Increase chart data query timeouts and caching for FAST iframe loads
CHART_DATA_CACHE_TIMEOUT = 86400    # Chart data cache for 24 hours (was 2 hours)
RESULTS_BACKEND_TIMEOUT = 2400      # Results backend timeout (40 minutes, was 10)
EXPLORE_FORM_DATA_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache", 
    "CACHE_DEFAULT_TIMEOUT": 86400,  # Form data cache for 24 hours (was 2 hours)
    "CACHE_KEY_PREFIX": "form_data_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

# Additional caching for faster dashboard loads
THUMBNAIL_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 86400,  # 24 hours for thumbnails
    "CACHE_KEY_PREFIX": "thumbnail_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

# Metadata cache for faster loads
METADATA_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 86400,  # 24 hours for metadata
    "CACHE_KEY_PREFIX": "metadata_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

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
    "EMBEDDED_SUPERSET_DEBUG": True,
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
    "ALERT_REPORTS": True,  # Disable email alerts in iframe
    
    # UI features (disabled for cleaner embedded iframe)
    "DISABLE_SHARE_CHART": True,   # Hide share buttons in embedded
    "DISABLE_EDIT_CHART": True,    # Hide edit chart in embedded
    "THUMBNAILS": True,            # Keep thumbnails for dashboard preview
    "OMNIBAR": True,               # Keep omnibar for search
    
    # Disable analytics tracking that causes external redirects
    "SCARF_ANALYTICS": False,
    "DISABLE_DATASET_SOURCE_EDIT": True,  # Can't edit datasets in embedded
    
    # SQL Lab features - fix autocomplete and query editor
    "SQLLAB_BACKEND_PERSISTENCE": True,  # Enable query editor state persistence
    "ENABLE_TEMPLATE_REMOVE_FILTERS": True,  # Template processing
    
    # Performance & Caching features for fast iframe loads
    "DASHBOARD_CACHE_WARMUP": True,  # Pre-warm cache for faster loads
    # "DYNAMIC_PLUGINS": True,  # Enable dynamic plugin loading
    "DASHBOARD_VIRTUALIZATION": True,  # Virtualize large dashboards
    "PRESTO_EXPAND_DATA": False,  # Disable for better performance
    "CACHE_IMPERSONATION": True,  # Cache impersonation for faster auth
    "CACHE_QUERY_BY_USER": True,  # Cache queries per user for speed
}

# CORS for iframe embedding
ENABLE_CORS = True
# Use the working CORS configuration from your old setup
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "http://localhost:8088,http://localhost:9000,https://insights.314ecorp.tech").split(",")
CORS_OPTIONS = {
    "allow_headers": "*",
    "expose_headers": "*", 
    "origins": ALLOWED_ORIGINS,
    "supports_credentials": True,
    "methods": ["GET", "POST", "OPTIONS", "PUT", "DELETE"],
    "max_age": 6000,
}

# Security headers for iframe embedding - Allow framing from allowed origins
HTTP_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-XSS-Protection': '1; mode=block',
    'X-Frame-Options': 'ALLOWALL',
}

# ========================
# DRILL-TO-DETAIL CONFIG
# ========================
# Enable drill-to-detail functionality in iframe
DRILL_TO_DETAIL_TIME_RANGE = "P1W"  # Default time range for drill-down
DRILL_TO_DETAIL_LIMIT = 10000       # Maximum rows for drill-to-detail

# Chart interaction settings
SUPERSET_WEBSERVER_TIMEOUT = 600    # Increased from 300 to 600 seconds (10 minutes)
SQLLAB_TIMEOUT = 600                # Increased from 300 to 600 seconds
SQLLAB_ASYNC_TIME_LIMIT_SEC = 600   # Increased from 300 to 600 seconds

# ========================
# SQL LAB CONFIGURATION
# ========================
# Fix "Unable to migrate query editor state" error
SQLLAB_BACKEND_PERSISTENCE = True  # Enable backend persistence for SQL Lab
SQLLAB_SAVE_WARNING_MESSAGE = None  # Disable save warning

# SQL Lab query settings
SQL_MAX_ROW = 100000  # Maximum rows to return
SQLLAB_DEFAULT_DBID = None  # No default database
DISPLAY_MAX_ROW = 10000  # Maximum rows to display

# Query Search Limit - helps with autocomplete
QUERY_SEARCH_LIMIT = 10000  # Increase from default

# SQL Lab autocomplete settings
SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT = 10  # Timeout for cost estimates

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
# Get SECRET_KEY from environment variable for deployment security
SECRET_KEY = os.getenv("SECRET_KEY")  # Default for development only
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
        return EncryptedType(*args, SECRET_KEY, **kwargs)

# Use our custom adapter for encrypted fields
SQLALCHEMY_ENCRYPTED_FIELD_TYPE_ADAPTER = ProductionDecryptionAdapter
# Use the same secret key for all JWT operations to maintain compatibility
GLOBAL_ASYNC_QUERIES_JWT_SECRET = SECRET_KEY

# JWT Authentication configuration (optional - enables Bearer token support)
JWT_ACCESS_TOKEN_EXPIRES = 86400  # 24 Hours
JWT_REFRESH_TOKEN_EXPIRES = 2592000  # 30 days

# Additional JWT settings for guest tokens
JWT_SECRET_KEY = SECRET_KEY
JWT_ALGORITHM = "HS256"

WEBDRIVER_BASEURL = os.getenv("WEBDRIVER_BASEURL", "http://superset:8088/insights")
WEBDRIVER_BASEURL_USER_FRIENDLY = os.getenv("WEBDRIVER_BASEURL_USER_FRIENDLY",WEBDRIVER_BASEURL)
GUEST_TOKEN_JWT_AUDIENCE = os.getenv("GUEST_TOKEN_JWT_AUDIENCE", "http://superset:8088/insights")
# Frontend configuration - ensure the frontend knows about URL prefix
def bootstrap_overrides(bootstrap_data):
    """Add URL prefix information to bootstrap data"""
    
    # CRITICAL: Set APPLICATION_ROOT for API calls - they work correctly
    # The double prefix was from window.location.href = "/absolute/path/" in SaveModal.tsx
    bootstrap_data["conf"]["APPLICATION_ROOT"] = "/insights"
    
    print("🔧 Bootstrap config: APPLICATION_ROOT set to /insights for API calls")
    print("   - Fixed SaveModal.tsx to use relative URLs for navigation")
    
    # This prevents double prefix issues (/insights/insights/)
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PORT"] = 8088
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PROTOCOL"] = "http"
    # bootstrap_data["conf"]["SUPERSET_WEBSERVER_BASEURL"] = "/insights"  # Removed to prevent double prefix
    

    bootstrap_data["conf"]["STATIC_ASSETS_BASE_URL"] = "/static"  # Relative to /insights base
    bootstrap_data["conf"]["STATIC_ASSETS_PREFIX"] = ""         # No additional prefix needed
    
    # Basic webserver config
    bootstrap_data["conf"]["WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["WEBSERVER_PORT"] = 8088
    
    # Ensure API client uses correct base URL and methods
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_TIMEOUT"] = 600
    bootstrap_data["conf"]["ENABLE_CORS"] = True
    
    return bootstrap_data

COMMON_BOOTSTRAP_OVERRIDES_FUNC = bootstrap_overrides

# Guest token configuration for iframe
# Using Admin role for embedded to ensure all features work (including drill-to-detail)
# Note: Gamma role can cause NoneType attribute errors in some cases
GUEST_ROLE_NAME = "Admin"
GUEST_TOKEN_JWT_SECRET = SECRET_KEY
GUEST_TOKEN_JWT_ALGO = "HS256"
GUEST_TOKEN_HEADER_NAME = "X-GuestToken"
GUEST_TOKEN_JWT_EXP_SECONDS = int(os.getenv("SUPERSET_GUEST_TOKEN_JWT_EXP_SECONDS", "86400"))

# Enable guest users to have drill-to-detail permissions
# This ensures Gamma role has necessary permissions for drill functionality
ENABLE_DRILL_TO_DETAIL_FOR_GUESTS = True

# Enable guest token authentication
ENABLE_GUEST_TOKEN = True


# Configure Talisman for iframe embedding
TALISMAN_CONFIG = {
    "content_security_policy": {
        "frame-ancestors": ["*"],  # Allow embedding in any iframe
    },
    "force_https": False
}

# Basic auth settings
AUTH_USER_REGISTRATION = False
AUTH_USER_REGISTRATION_ROLE = "Public"
PUBLIC_ROLE_LIKE = "Admin"  # Must match GUEST_ROLE_NAME for embedded to work!

# CSRF settings - Completely disable CSRF protection
WTF_CSRF_ENABLED = False
WTF_CSRF_SSL_STRICT = False
WTF_CSRF_TIME_LIMIT = None
WTF_CSRF_METHODS = []

# Session configuration to prevent stale user loading issues
# INCREASED: From 30 minutes to 8 hours for longer sessions
PERMANENT_SESSION_LIFETIME = 28800  # 8 hours (was 1800 = 30 minutes)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = False  # Set to True in production with HTTPS
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_PATH = '/insights'  # Ensure cookies are scoped to URL prefix
WTF_CSRF_COOKIE_PATH = "/insights"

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
FAB_SECURITY_MANAGER_CLASS = 'superset.security.SupersetSecurityManager'

# ========================
# LOGGING
# ========================
LOG_LEVEL = "INFO"
ENABLE_TIME_ROTATE = True

# Suppress common development warnings
logging.getLogger('sqlalchemy_utils.types.encrypted').setLevel(logging.WARNING)
logging.getLogger('root').setLevel(logging.ERROR)  # This will hide the LocalProxy warning
