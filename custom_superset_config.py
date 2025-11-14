import logging
import os

from flask_caching.backends.rediscache import RedisCache
from superset.config import *

# Configure logging for API request tracking
# Note: basicConfig only works if not already configured
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

# Flask app initialization hook for request logging
def FLASK_APP_MUTATOR(app):
    """Mutator function to add request logging and URL fixing"""
    
    @app.before_request
    def log_incoming_requests():
        """Log all incoming API requests and check for /insights prefix"""
        from flask import request
        import logging
        
        path = request.path
        method = request.method
        is_api_call = '/api/' in path
        
        if is_api_call:
            # Check if /insights prefix is present in the full URL or script_root
            # When APPLICATION_ROOT is set, request.path is relative to the root,
            # so we need to check request.script_root or the full URL
            full_url = request.url
            script_root = request.script_root or ''
            has_insights = '/insights' in full_url or script_root == '/insights'
            
            if not has_insights:
                # Use print for immediate visibility in console
                print(f"\n{'='*80}")
                print(f"❌ INCOMING API REQUEST MISSING /insights PREFIX")
                print(f"   Method: {method}")
                print(f"   Path: {path}")
                print(f"   Script Root: {script_root}")
                print(f"   Full URL: {full_url}")
                print(f"   Referer: {request.referrer or 'N/A'}")
                print(f"{'='*80}\n")
                # Also log via logging system
                logging.warning(
                    f"❌ INCOMING API REQUEST MISSING /insights PREFIX: "
                    f"{method} {path} (Full URL: {full_url})"
                )
            # Don't log successful API calls to reduce noise - they're working correctly
        # Log all requests in debug mode
        elif logging.getLogger().isEnabledFor(logging.DEBUG):
            logging.debug(f"Request: {method} {path}")

    @app.after_request
    def fix_redirects_preserve_insights(response):
        """Ensure ALL redirects preserve /insights prefix"""
        
        if response.status_code in [301, 302, 303, 307, 308]:
            location = response.headers.get("Location", "")
            original_location = location
            
            # Fix double /static/static/ in redirect URLs FIRST (before other fixes)
            if "/static/static/" in location:
                location = location.replace("/static/static/", "/static/")
                response.headers["Location"] = location
                print(f"🔧 Fixed double static in redirect: {original_location} → {location}")
            
            # Fix relative URLs that are missing /insights
            if location.startswith("/") and not location.startswith("/insights"):
                # Add /insights prefix
                location = "/insights" + location
                response.headers["Location"] = location
                print(f"🔧 Fixed redirect: {original_location} → {location}")
            
            # Fix double prefix
            if "/insights/insights/" in location:
                location = location.replace("/insights/insights/", "/insights/")
                response.headers["Location"] = location
                print(f"🔧 Fixed double prefix: {original_location} → {location}")
            
            # Log the final URL
            print(f"📍 Redirect: {response.status_code} → {location}")
        
        # Fix static file URLs in HTML response content
        # This handles cases where Flask-AppBuilder generates static URLs incorrectly
        if response.content_type and 'text/html' in response.content_type:
            try:
                content = response.get_data(as_text=True)
                original_content = content
                
                # Fix /static/insights/static/... → /insights/static/...
                # This happens when templates generate /insights/static/... but something adds /static/ at the beginning
                content = content.replace('/static/insights/static/', '/insights/static/')
                
                # Fix double /static/static/ in HTML content
                content = content.replace('/static/static/', '/static/')
                content = content.replace('/insights/static/static/', '/insights/static/')
                
                # Fix missing /insights prefix for static assets
                # Pattern: href="/static/... or src="/static/... (but not /insights/static/)
                import re
                # Fix href="/static/... that don't have /insights (but preserve /insights/static/)
                def fix_static_url(match):
                    attr = match.group(1)  # href or src
                    url = match.group(2)   # /static/...
                    # Only fix if it doesn't already have /insights
                    if not url.startswith('/insights'):
                        return f'{attr}="/insights{url}"'
                    return match.group(0)  # Keep as-is
                
                content = re.sub(
                    r'(href|src)=["\'](/static/[^"\']+)["\']',
                    fix_static_url,
                    content
                )
                
                if content != original_content:
                    response.set_data(content)
                    print(f"🔧 Fixed static URLs in HTML response (double static and missing /insights)")
            except Exception as e:
                # Don't fail if we can't fix the content
                print(f"⚠️  Could not fix HTML content: {e}")
        
        return response
    
    return app

# Flask needs to know it's under /insights for proper URL generation
APPLICATION_ROOT = "/insights"
# CRITICAL: STATIC_ASSETS_PREFIX is used in templates as {{ assets_prefix }}
# Set it to /insights so templates generate correct URLs like /insights/static/...
STATIC_ASSETS_PREFIX = "/insights"  # Must include /insights for template URL generation

# Override APP_ICON to include /insights prefix
# The navbar template (appbuilder/navbar.html) uses {{ appbuilder.app_icon }} directly
# without assets_prefix, so we need to include /insights in the path here
APP_ICON = "/insights/static/assets/images/superset-logo-horiz.png"

WTF_CSRF_TIME_LIMIT = None
ENABLE_PROXY_FIX= True
SUPERSET_SECRET_KEY=os.getenv("SUPERSET_SECRET_KEY")
PRODUCTION_SECRET_KEY=os.getenv("PRODUCTION_SECRET_KEY")
ASYNC_QUERY_JWT_SECRET=PRODUCTION_SECRET_KEY
# CRITICAL: Set static URL path - Flask will automatically prepend APPLICATION_ROOT
STATIC_URL_PATH = "/static"
SUPERSET_APP_ROOT = "/insights"
ASSET_BASE_URL = ""  # Empty so Flask uses APPLICATION_ROOT

# Force Flask url_for() to use APPLICATION_ROOT
# This ensures all URLs generated in templates include /insights
PREFERRED_URL_SCHEME = "https"  # Changed from http to match production
# Flask URL prefix configuration
WEBSERVER_ADDRESS = "0.0.0.0"
WEBSERVER_PORT = 8088

# KVRocks Redis cache configuration
CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 86400,  # 24 hours (was 300 = 5 minutes)
    "CACHE_KEY_PREFIX": "superset_",
    "CACHE_REDIS_HOST": os.getenv("REDIS_HOST", "localhost"),
    "CACHE_REDIS_PORT": int(os.getenv("REDIS_PORT", "6379")),
}

# Only add password if it's set in environment variables
redis_password = os.getenv("REDIS_PASSWORD")
if redis_password:
    CACHE_CONFIG["CACHE_REDIS_PASSWORD"] = redis_password

# Only add DB number if it's set in environment variables (KVRocks might not use this)
redis_db = os.getenv("REDIS_DB")
if redis_db:
    CACHE_CONFIG["CACHE_REDIS_DB"] = int(redis_db)

# Additional cache configs for different cache types
DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 86400  # 24 hours for data

EXPLORE_FORM_DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
EXPLORE_FORM_DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 86400  # 24 hours for form data

FILTER_STATE_CACHE_CONFIG = CACHE_CONFIG.copy()
FILTER_STATE_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 86400  # 24 hours for filter state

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
URL_SCHEME = "http"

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

# ========================
# CELERY CONFIGURATION (for async queries)
# ========================
# Celery is required for GLOBAL_ASYNC_QUERIES to work
# 
# IMPORTANT: If using KVRocks (which has limited Lua script support), you have two options:
# 1. Use RabbitMQ as broker (recommended) - no Lua scripts needed
# 2. Use a separate Redis instance for Celery (with full Lua support)
# 
# KVRocks cannot reliably be used as Celery broker due to NOSCRIPT errors.
# See KVROCKS_CELERY_SOLUTION.md for details.
from celery.schedules import crontab


class CeleryConfig:
    # Option 1: Use RabbitMQ as broker (recommended for KVRocks users)
    # RabbitMQ doesn't require Lua scripts, so it works with any Redis-compatible cache
    RABBITMQ_HOST = os.getenv("RABBITMQ_HOST")
    RABBITMQ_PORT = os.getenv("RABBITMQ_PORT", "5672")
    RABBITMQ_USER = os.getenv("RABBITMQ_USER", "superset")
    RABBITMQ_PASSWORD = os.getenv("RABBITMQ_PASSWORD", "")
    RABBITMQ_VHOST = os.getenv("RABBITMQ_VHOST", "/")
    
    # Option 2: Use separate Redis instance for Celery (if you can deploy one)
    CELERY_REDIS_HOST = os.getenv("CELERY_REDIS_HOST")  # Separate Redis for Celery
    CELERY_REDIS_PORT = os.getenv("CELERY_REDIS_PORT", "6379")
    CELERY_REDIS_PASSWORD = os.getenv("CELERY_REDIS_PASSWORD", "")
    
    # Determine which broker to use
    # Priority: RabbitMQ > Separate Redis > KVRocks (with warnings)
    if RABBITMQ_HOST:
        # Use RabbitMQ as broker (no Lua scripts needed)
        if RABBITMQ_PASSWORD:
            broker_url = f"amqp://{RABBITMQ_USER}:{RABBITMQ_PASSWORD}@{RABBITMQ_HOST}:{RABBITMQ_PORT}{RABBITMQ_VHOST}"
        else:
            broker_url = f"amqp://{RABBITMQ_USER}@{RABBITMQ_HOST}:{RABBITMQ_PORT}{RABBITMQ_VHOST}"
        # Use KVRocks for result backend (simple key-value, no Lua needed)
        redis_password = os.getenv("REDIS_PASSWORD", "")
        if redis_password:
            result_backend = f"redis://:{redis_password}@{REDIS_HOST}:{REDIS_PORT}/1"
        else:
            result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/1"
    elif CELERY_REDIS_HOST:
        # Use separate Redis instance for Celery (with full Lua support)
        if CELERY_REDIS_PASSWORD:
            broker_url = f"redis://:{CELERY_REDIS_PASSWORD}@{CELERY_REDIS_HOST}:{CELERY_REDIS_PORT}/0"
            result_backend = f"redis://:{CELERY_REDIS_PASSWORD}@{CELERY_REDIS_HOST}:{CELERY_REDIS_PORT}/0"
        else:
            broker_url = f"redis://{CELERY_REDIS_HOST}:{CELERY_REDIS_PORT}/0"
            result_backend = f"redis://{CELERY_REDIS_HOST}:{CELERY_REDIS_PORT}/0"
    else:
        # Fallback: Use KVRocks (will have NOSCRIPT errors - NOT RECOMMENDED)
        import warnings
        warnings.warn(
            "Using KVRocks as Celery broker. KVRocks has limited Lua script support, "
            "which will cause NOSCRIPT errors. Consider using RabbitMQ or a separate Redis instance. "
            "See KVROCKS_CELERY_SOLUTION.md for details.",
            UserWarning
        )
        redis_password = os.getenv("REDIS_PASSWORD", "")
        if redis_password:
            broker_url = f"redis://:{redis_password}@{REDIS_HOST}:{REDIS_PORT}/0"
            result_backend = f"redis://:{redis_password}@{REDIS_HOST}:{REDIS_PORT}/0"
        else:
            broker_url = f"redis://{REDIS_HOST}:{REDIS_PORT}/0"
            result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/0"

    # Import tasks that Celery workers need to execute
    # Note: async_queries tasks are auto-discovered via celery_app.task decorator
    imports = (
        "superset.sql_lab",
        "superset.tasks.scheduler",
        "superset.tasks.thumbnails",
        "superset.tasks.cache",
    )

    # Worker configuration
    worker_prefetch_multiplier = 10  # Prefetch 10 tasks at a time
    task_acks_late = True  # Acknowledge tasks after completion (safer)

    # Transport options
    # For RabbitMQ: These options are ignored (RabbitMQ uses AMQP protocol)
    # For Redis: These help with Lua script compatibility (but KVRocks still won't work reliably)
    # The NOSCRIPT error occurs when using KVRocks because it has limited Lua script support
    broker_transport_options = {
        "visibility_timeout": 3600,  # 1 hour
        "retry_policy": {
            "timeout": 5.0,
            "max_retries": 3,
        },
        "health_check_interval": 30,
        "socket_keepalive": True,
        "socket_keepalive_options": {},
        # Connection pool settings to maintain stable connections
        "connection_pool_kwargs": {
            "retry_on_timeout": True,
            "health_check_interval": 30,
            "decode_responses": False,  # Keep binary responses for compatibility
        },
        # Limit connections to avoid script caching issues across pools
        "max_connections": 10,
        # Ensure kombu uses a single connection for script operations
        "single_client": False,  # Allow multiple clients but share script cache
    }
    
    # Result backend options (same as broker for consistency)
    result_backend_transport_options = {
        "retry_policy": {
            "timeout": 5.0,
            "max_retries": 3,
        },
        "health_check_interval": 30,
        "socket_keepalive": True,
        "socket_keepalive_options": {},
        "connection_pool_kwargs": {
            "retry_on_timeout": True,
            "health_check_interval": 30,
            "decode_responses": False,
        },
        "max_connections": 10,
    }
    
    # Additional Celery settings to handle Redis script issues
    # These ensure Celery can recover from NOSCRIPT errors
    task_reject_on_worker_lost = True  # Reject tasks if worker dies
    task_acks_on_failure_or_timeout = True  # Acknowledge failed tasks
    
    # Broker connection retry settings
    # This helps when Redis is temporarily unavailable or scripts need reloading
    broker_connection_retry = True
    broker_connection_retry_on_startup = True  # Retry on startup (important for script loading)
    broker_connection_max_retries = 10
    
    # Additional workaround for NOSCRIPT errors
    # Force kombu to use a fresh connection pool that will load scripts
    # This helps when Redis was restarted and scripts were cleared
    broker_connection_retry_delay = 2.0  # Wait 2 seconds between retries
    broker_pool_limit = 10  # Limit connection pool size

    # Task rate limiting
    task_annotations = {
        "sql_lab.get_sql_results": {
            "rate_limit": "100/s",
        },
        "load_chart_data_into_cache": {
            "rate_limit": "10/s",  # Limit chart data queries
        },
    }

    # Scheduled tasks (for reports, alerts, etc.)
    beat_schedule = {
        "reports.scheduler": {
            "task": "reports.scheduler",
            "schedule": crontab(minute="*", hour="*"),  # Every minute
        },
        "reports.prune_log": {
            "task": "reports.prune_log",
            "schedule": crontab(minute=0, hour=0),  # Daily at midnight
        },
    }

# Set Celery configuration
CELERY_CONFIG = CeleryConfig

# ========================
# HOW TO START CELERY WORKERS
# ========================
# Celery workers must be running separately from the web server for async queries to work.
#
# Option 1: Manual start (development/testing)
#   celery --app=superset.tasks.celery_app:app worker --pool=prefork -O fair -c 4
#
# Option 2: Using Docker Compose
#   Add a celery-worker service to your docker-compose.yml:
#     celery-worker:
#       image: your-superset-image
#       command: celery --app=superset.tasks.celery_app:app worker --pool=prefork -O fair -c 4
#       environment:
#         - SUPERSET_CONFIG_PATH=/app/custom_superset_config.py
#         - REDIS_HOST=redis
#         - REDIS_PORT=6379
#
# Option 3: Using Kubernetes
#   Deploy a separate Deployment for Celery workers with:
#     command: ["celery", "--app=superset.tasks.celery_app:app", "worker", "--pool=prefork", "-O", "fair", "-c", "4"]
#
# Option 4: Using systemd (production)
#   Create /etc/systemd/system/superset-celery-worker.service:
#     [Unit]
#     Description=Superset Celery Worker
#     After=network.target redis.service
#
#     [Service]
#     Type=forking
#     User=superset
#     WorkingDirectory=/app
#     ExecStart=/path/to/venv/bin/celery --app=superset.tasks.celery_app:app worker --pool=prefork -O fair -c 4
#     Restart=always
#
#     [Install]
#     WantedBy=multi-user.target
#
# Then: systemctl enable superset-celery-worker && systemctl start superset-celery-worker
#
# NOTE: Both web server and workers MUST use the same config file and Redis instance!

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

# ========================
# SQL LAB RESULTS BACKEND (for async query results storage)
# ========================
# This is used to store SQL Lab query results when using async execution
# CRITICAL: This is separate from Celery's result_backend
# KVRocks works fine for this as it only needs simple key-value operations (no Lua scripts)
RESULTS_BACKEND_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": RESULTS_BACKEND_TIMEOUT,
    "CACHE_KEY_PREFIX": "superset_results_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": int(REDIS_PORT) if REDIS_PORT else 6379,
    "CACHE_REDIS_DB": "2",  # Use DB 2 for SQL Lab results (separate from other caches)
}
# Add password if set
redis_password = os.getenv("REDIS_PASSWORD", "")
if redis_password:
    RESULTS_BACKEND_CONFIG["CACHE_REDIS_PASSWORD"] = redis_password

# Create RedisCache instance from config (RESULTS_BACKEND requires a cache object, not a dict)
RESULTS_BACKEND = RedisCache(
    host=RESULTS_BACKEND_CONFIG["CACHE_REDIS_HOST"],
    port=RESULTS_BACKEND_CONFIG["CACHE_REDIS_PORT"],
    password=RESULTS_BACKEND_CONFIG.get("CACHE_REDIS_PASSWORD"),
    db=int(RESULTS_BACKEND_CONFIG["CACHE_REDIS_DB"]),
    key_prefix=RESULTS_BACKEND_CONFIG["CACHE_KEY_PREFIX"],
    default_timeout=RESULTS_BACKEND_CONFIG["CACHE_DEFAULT_TIMEOUT"],
)

# Enable MessagePack for faster serialization (KVRocks supports binary data)
RESULTS_BACKEND_USE_MSGPACK = True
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
    "GLOBAL_ASYNC_QUERIES": True,  # Enable async queries for better performance on long-running queries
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


# WebSocket transport - fallback to polling if WebSocket server not available
# Set to "polling" if you don't want to run the WebSocket server
GLOBAL_ASYNC_QUERIES_TRANSPORT = os.getenv("GLOBAL_ASYNC_QUERIES_TRANSPORT", "ws")  # Use WebSocket for real-time updates
GLOBAL_ASYNC_QUERIES_POLLING_DELAY = int(os.getenv("GLOBAL_ASYNC_QUERIES_POLLING_DELAY", "500"))  # 500ms polling delay if using polling

# If WebSocket server is not available, the frontend will automatically fall back to polling
# This is normal and expected if you haven't started the superset-websocket server

# WebSocket URL - CRITICAL: Must include /insights prefix if WebSocket server is behind same proxy
# For production: Use wss:// with your domain
# For local dev: Use ws:// with localhost (NOT 127.0.0.1) to ensure cookies are sent
# Cookies set from localhost won't be sent to 127.0.0.1 (different origin)
websocket_host = os.getenv("WEBSOCKET_HOST", "localhost")
websocket_port = os.getenv("WEBSOCKET_PORT", "8080")
websocket_protocol = os.getenv("WEBSOCKET_PROTOCOL", "ws")  # Use "wss" for HTTPS in production

# Construct WebSocket URL with /insights prefix
# Note: Remove trailing slash as WebSocket connections work better without it
GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL = os.getenv(
    "GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL",
    f"{websocket_protocol}://{websocket_host}:{websocket_port}/insights"
)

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
    "X-Content-Type-Options": "nosniff",
    "X-XSS-Protection": "1; mode=block",
    "X-Frame-Options": "ALLOWALL",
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
# Get SECRET_KEY from environment variable - use as-is from user's config
SECRET_KEY = os.getenv("SECRET_KEY")

# Helper function to extend secret to at least 32 bytes by repeating it
def extend_secret_to_32_bytes(secret: str) -> str:
    """Extend a secret to at least 32 bytes by repeating it deterministically"""
    if not secret:
        return secret
    if len(secret) >= 32:
        return secret
    # Repeat the secret until we have at least 32 bytes
    multiplier = (32 // len(secret)) + 1
    extended = (secret * multiplier)[:32]
    return extended

# Custom encrypted field adapter using the staging decryption key
from typing import Any, Optional

from sqlalchemy import TypeDecorator

from superset.utils.encrypt import AbstractEncryptedFieldAdapter, EncryptedType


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

async_query_jwt_secret = os.getenv("ASYNC_QUERY_JWT_SECRET") or SECRET_KEY
if async_query_jwt_secret and len(async_query_jwt_secret) < 32:
    # Extend the user's secret to 32 bytes by repeating it deterministically
    # This allows you to use your 20-character secret - it will be extended automatically
    original_length = len(async_query_jwt_secret)
    async_query_jwt_secret = extend_secret_to_32_bytes(async_query_jwt_secret)
    print(f"🔐 Extended JWT secret from {original_length} to {len(async_query_jwt_secret)} bytes")
GLOBAL_ASYNC_QUERIES_JWT_SECRET = async_query_jwt_secret

# JWT Cookie configuration for async queries
# CRITICAL: Cookie must be accessible to WebSocket connections
# Set path to "/" to make cookie available to all paths (including WebSocket on different port)
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_NAME = "async-token"
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_SECURE = False  # Set to True in production with HTTPS
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_SAMESITE = "Lax"  # Allow cookie to be sent with WebSocket
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_DOMAIN = None  # None means current domain (works for localhost)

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
    """
    Add URL prefix information to bootstrap data.
    This function modifies the data that becomes bootstrapData.common.conf in the frontend.
    """
    
    # CRITICAL: Set APPLICATION_ROOT - this becomes bootstrapData.common.conf.APPLICATION_ROOT
    # The frontend setupClient.ts reads this and sets it as baseUrl for SupersetClient
    bootstrap_data["conf"]["APPLICATION_ROOT"] = "/insights"
    bootstrap_data["conf"]["SERVER_ROOT"] = "/insights"
    
    # Webserver configuration
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PORT"] = 8088
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PROTOCOL"] = "http"
    # bootstrap_data["conf"]["SUPERSET_WEBSERVER_BASEURL"] = "/insights"  # Removed to prevent double prefix

    # Static assets - templates use STATIC_ASSETS_PREFIX as {{ assets_prefix }}
    # CRITICAL: STATIC_ASSETS_PREFIX must be /insights so templates generate correct URLs
    bootstrap_data["conf"]["STATIC_ASSETS_BASE_URL"] = "/insights/static"
    bootstrap_data["conf"]["STATIC_ASSETS_PREFIX"] = "/insights"  # Must match STATIC_ASSETS_PREFIX config
    
    # Basic webserver config
    bootstrap_data["conf"]["WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["WEBSERVER_PORT"] = 8088
    
    # Timeouts and CORS
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_TIMEOUT"] = 600
    bootstrap_data["conf"]["ENABLE_CORS"] = True
    
    # Debug: Log what we're setting (this becomes common.conf in final payload)
    print("🔧 Bootstrap overrides applied (becomes bootstrapData.common.conf):")
    print(f"   APPLICATION_ROOT: {bootstrap_data['conf'].get('APPLICATION_ROOT')}")
    print(f"   SERVER_ROOT: {bootstrap_data['conf'].get('SERVER_ROOT')}")
    print(f"   STATIC_ASSETS_BASE_URL: {bootstrap_data['conf'].get('STATIC_ASSETS_BASE_URL')}")
    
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
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_PATH = "/insights"  # Ensure cookies are scoped to URL prefix
WTF_CSRF_COOKIE_PATH = "/insights"

# Flask-AppBuilder URL prefix handling - ensure proper redirect behavior
# CRITICAL: Configure Flask-AppBuilder for SPA mode
SILENCE_FAB = False  # Silence Flask-AppBuilder warnings
FAB_ADD_SECURITY_VIEWS = True  # Keep security views for authentication
FAB_ADD_SECURITY_PERMISSION_VIEW = False
FAB_ADD_SECURITY_PERMISSION_VIEWS_VIEW = False 
FAB_ADD_SECURITY_VIEW_MENU_VIEW = False

# Critical Flask configuration to force URL prefix in all URL generation
PREFERRED_URL_SCHEME = "http"
SERVER_NAME = None  # Don't set server name to avoid absolute URL generation
USE_X_SENDFILE = False

FAB_STATIC_FOLDER = "../superset/static/appbuilder"
FAB_STATIC_URL_PATH = "/appbuilder"

# Force all authentication views to use SPA mode
FAB_AUTH_LIMITED_REG = False
FAB_AUTH_TYPE = 1  # Database authentication
FAB_SECURITY_MANAGER_CLASS = "superset.security.SupersetSecurityManager"

# ========================
# LOGGING
# ========================
LOG_LEVEL = "INFO"
ENABLE_TIME_ROTATE = True

# Set up logger for API request tracking
api_logger = logging.getLogger('superset.api_requests')
api_logger.setLevel(logging.INFO)

# Suppress common development warnings
logging.getLogger("sqlalchemy_utils.types.encrypted").setLevel(logging.WARNING)
logging.getLogger("root").setLevel(logging.ERROR)  # This will hide the LocalProxy warning
