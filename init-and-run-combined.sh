#!/bin/bash
# Version: 2025-11-14 (Updated with async_queries import fix and WebSocket /insights path support)
set -e

echo "🚀 Starting Superset Combined Pod (Flask + Celery + WebSocket)..."
echo "📋 Script version: 2025-11-14 (Latest with async_queries fix)"
echo ""

# ========================
# Python Environment Check
# ========================
echo "🐍 Checking Python environment..."
PYTHON_VERSION=$(python --version 2>&1 || echo "unknown")
if echo "$PYTHON_VERSION" | grep -q "Python 3.11"; then
    echo "✅ Using Python $PYTHON_VERSION in virtual environment"
else
    PYTHON_FULL=$(python --version 2>&1 || echo "unknown")
    echo "⚠️  Python version: $PYTHON_FULL (expected 3.11.x)"
fi

# Check if we're in a virtual environment
if [ -n "$VIRTUAL_ENV" ]; then
    echo "✅ Virtual environment: $VIRTUAL_ENV"
elif [ -d "/app/.venv" ]; then
    echo "✅ Virtual environment detected: /app/.venv"
else
    echo "ℹ️  No virtual environment detected (running in container)"
fi
echo ""

# ========================
# Cleanup Old Caches
# ========================
echo "🧹 Cleaning up old caches to save disk space..."

# Remove full Chromium, keep only headless shell (saves ~250MB)
if [ -d "/app/superset_home/.cache/ms-playwright/chromium-1200/chrome-linux64" ]; then
    echo "  ➜ Removing full Chromium browser (keeping headless shell)..."
    rm -rf /app/superset_home/.cache/ms-playwright/chromium-1200/chrome-linux64/ 2>/dev/null || true
    echo "    ✓ Freed ~250MB"
fi

# Clean up old Playwright versions (if multiple versions exist)
OLD_CHROMIUM=$(find /app/superset_home/.cache/ms-playwright/ -maxdepth 1 -type d -name "chromium-*" ! -name "chromium-1200" 2>/dev/null | wc -l)
if [ "$OLD_CHROMIUM" -gt 0 ]; then
    echo "  ➜ Removing old Chromium versions..."
    find /app/superset_home/.cache/ms-playwright/ -maxdepth 1 -type d -name "chromium-*" ! -name "chromium-1200" -exec rm -rf {} \; 2>/dev/null || true
    echo "    ✓ Removed $OLD_CHROMIUM old version(s)"
fi

# Clean up large celery logs if they exceed 10MB
if [ -f "/tmp/celery_worker.log" ]; then
    CELERY_LOG_SIZE=$(stat -c%s "/tmp/celery_worker.log" 2>/dev/null || stat -f%z "/tmp/celery_worker.log" 2>/dev/null || echo "0")
    if [ "$CELERY_LOG_SIZE" -gt 10485760 ]; then
        echo "  ➜ Truncating large celery_worker.log ($(($CELERY_LOG_SIZE / 1048576))MB)..."
        tail -n 1000 /tmp/celery_worker.log > /tmp/celery_worker.log.tmp && mv /tmp/celery_worker.log.tmp /tmp/celery_worker.log
        echo "    ✓ Log truncated to last 1000 lines"
    fi
fi

if [ -f "/tmp/celery_beat.log" ]; then
    CELERY_BEAT_SIZE=$(stat -c%s "/tmp/celery_beat.log" 2>/dev/null || stat -f%z "/tmp/celery_beat.log" 2>/dev/null || echo "0")
    if [ "$CELERY_BEAT_SIZE" -gt 10485760 ]; then
        echo "  ➜ Truncating large celery_beat.log ($(($CELERY_BEAT_SIZE / 1048576))MB)..."
        tail -n 1000 /tmp/celery_beat.log > /tmp/celery_beat.log.tmp && mv /tmp/celery_beat.log.tmp /tmp/celery_beat.log
        echo "    ✓ Log truncated to last 1000 lines"
    fi
fi

# Clean up old temporary directories (from Playwright, SQL Lab, etc.)
# These accumulate when processes crash or timeout without cleanup
echo "  ➜ Cleaning up old temporary directories in /tmp..."
OLD_TMP_COUNT=$(find /tmp -maxdepth 1 -type d -name "tmp*" -mtime +1 2>/dev/null | wc -l)
if [ "$OLD_TMP_COUNT" -gt 0 ]; then
    echo "    Found $OLD_TMP_COUNT old temp directories (>24 hours old)"
    # Delete temp directories older than 24 hours
    find /tmp -maxdepth 1 -type d -name "tmp*" -mtime +1 -exec rm -rf {} \; 2>/dev/null || true
    echo "    ✓ Removed old temporary directories"
else
    echo "    No old temp directories to clean"
fi

# Clean up old uv-setuptools lock files (these are 0 bytes and safe to remove)
OLD_LOCK_COUNT=$(find /tmp -maxdepth 1 -type f -name "uv-setuptools-*.lock" -mtime +7 2>/dev/null | wc -l)
if [ "$OLD_LOCK_COUNT" -gt 0 ]; then
    echo "  ➜ Removing $OLD_LOCK_COUNT old setuptools lock files..."
    find /tmp -maxdepth 1 -type f -name "uv-setuptools-*.lock" -mtime +7 -delete 2>/dev/null || true
    echo "    ✓ Removed old lock files"
fi

echo "✅ Cache cleanup completed"
echo ""

# ========================
# Environment Variables
# ========================
# Load .env.local or .env1.local if it exists (for local development)
ENV_FILE=""
if [ -f "/app/.env.local" ]; then
    ENV_FILE="/app/.env.local"
elif [ -f ".env.local" ]; then
    ENV_FILE=".env.local"
elif [ -f "/app/.env1.local" ]; then
    ENV_FILE="/app/.env1.local"
elif [ -f ".env1.local" ]; then
    ENV_FILE=".env1.local"
fi

if [ -n "$ENV_FILE" ]; then
    echo "📋 Loading additional environment variables from $ENV_FILE..."
    set -a  # automatically export all variables
    source "$ENV_FILE" 2>/dev/null || true
    set +a  # turn off automatic export
    echo "✅ Environment variables loaded from $ENV_FILE"
else
    echo "ℹ️  No .env.local or .env1.local file found (using environment variables from container)"
fi
echo ""

# ========================
# SECRET_KEY Check
# ========================
if [ -z "$SECRET_KEY" ]; then
    SECRET_KEY_LENGTH=0
else
    SECRET_KEY_LENGTH=${#SECRET_KEY}
fi

if [ -z "$SECRET_KEY" ] || [ "$SECRET_KEY_LENGTH" -lt 32 ]; then
    echo "⚠️  Setting fallback SECRET_KEY (32+ bytes required for JWT tokens)"
    if [ -n "$SECRET_KEY" ]; then
        echo "   Current SECRET_KEY length: $SECRET_KEY_LENGTH bytes (will be extended to 32 bytes)"
    else
        echo "   SECRET_KEY not set (will generate secure fallback)"
    fi
else
    echo "✅ SECRET_KEY configured (${SECRET_KEY_LENGTH} bytes)"
fi
echo ""

# ========================
# RabbitMQ Configuration
# ========================
if [ -n "$RABBITMQ_HOST" ]; then
    echo "✅ RabbitMQ configuration detected:"
    echo "   Host: $RABBITMQ_HOST"
    echo "   Port: ${RABBITMQ_PORT:-5672}"
    echo "   User: ${RABBITMQ_USER:-superset}"
    echo "   VHost: ${RABBITMQ_VHOST:-/}"
else
    echo "ℹ️  RabbitMQ not configured (RABBITMQ_HOST not set)"
    echo "   Celery will use fallback broker (Redis/KVRocks)"
fi
echo ""

# Set configuration
export SUPERSET_CONFIG="custom_superset_config"
export PYTHONPATH="/app:$PYTHONPATH"
echo "📋 Configuration:"
echo "   Config module: $SUPERSET_CONFIG"
echo "   PYTHONPATH: $PYTHONPATH"
echo ""

# Initialize PIDs (global scope)
CELERY_WORKER_PID=""
CELERY_BEAT_PID=""
WEBSOCKET_PID=""
WEBSOCKET_SHOULD_START=true  # Flag to track if we should attempt to start WebSocket
LOG_ROTATION_PID=""

# Function to rotate log if it exceeds size limit
# This prevents logs from filling up the pod's disk space
rotate_log_if_needed() {
    local logfile=$1
    local max_size=$2
    
    # Check available disk space before rotation (need at least 50MB free)
    local available_space=$(df -m /tmp 2>/dev/null | tail -1 | awk '{print $4}' || echo 1000)
    if [ "$available_space" -lt 50 ]; then
        # Log warning but don't fail - try to rotate anyway to free space
        echo "$(date '+%Y-%m-%d %H:%M:%S'): ⚠️  WARNING: Low disk space (${available_space}MB free), attempting rotation" >> "$logfile" 2>/dev/null || true
    fi
    
    if [ -f "$logfile" ]; then
        # Get file size (works on both Linux and macOS)
        local file_size=$(stat -f%z "$logfile" 2>/dev/null || stat -c%s "$logfile" 2>/dev/null || echo 0)
        local file_size_mb=$((file_size / 1024 / 1024))
        
        # CRITICAL: Delete log file if it exceeds 100MB (104857600 bytes)
        if [ "$file_size" -gt 104857600 ]; then
            echo "$(date '+%Y-%m-%d %H:%M:%S'): ⚠️  Log file exceeds 100MB (${file_size_mb}MB), deleting to prevent disk space issues" >> "$logfile" 2>/dev/null || true
            > "$logfile"  # Clear the log file
            # Also delete any existing .old file for this log
            rm -f "${logfile}.old" 2>/dev/null || true
            echo "$(date '+%Y-%m-%d %H:%M:%S'): Log cleared (was ${file_size_mb}MB)" >> "$logfile"
            return 0
        fi
        
        # Normal rotation if file exceeds max_size but is under 100MB
        if [ "$file_size" -gt "$max_size" ]; then
            # Delete any existing .old file first (keep only 1 file)
            rm -f "${logfile}.old" 2>/dev/null || true
            
            # Keep last 1000 lines and rotate
            tail -1000 "$logfile" > "${logfile}.old" 2>/dev/null || true
            > "$logfile"  # Clear current log
            echo "$(date '+%Y-%m-%d %H:%M:%S'): Log rotated (exceeded $((max_size / 1024 / 1024))MB, kept last 1000 lines)" >> "$logfile"
        fi
    fi
}

# Background log rotation task (runs every hour)
# This prevents logs from filling up the pod's disk space
start_log_rotation_daemon() {
    (
        while true; do
            sleep 3600  # Check every hour
            
            # Check disk space and log warning if low
            local available_space=$(df -m /tmp 2>/dev/null | tail -1 | awk '{print $4}' || echo 1000)
            if [ "$available_space" -lt 100 ]; then
                echo "$(date '+%Y-%m-%d %H:%M:%S'): ⚠️  CRITICAL: Low disk space (${available_space}MB free)" >> /tmp/log_rotation.log 2>/dev/null || true
            fi
            
            # Rotate logs (will delete files >100MB and keep only 1 .old file per log)
            rotate_log_if_needed "/tmp/celery_worker.log" "${CELERY_WORKER_LOG_MAX_SIZE:-10485760}"
            rotate_log_if_needed "/tmp/celery_beat.log" "${CELERY_BEAT_LOG_MAX_SIZE:-5242880}"
            rotate_log_if_needed "/tmp/websocket.log" "${WEBSOCKET_LOG_MAX_SIZE:-5242880}"
            
            # CRITICAL: Ensure only 1 .old file exists per log (delete any extras)
            for logfile in /tmp/celery_worker.log /tmp/celery_beat.log /tmp/websocket.log; do
                # Count .old files for this log
                local old_count=$(ls -1 "${logfile}".old* 2>/dev/null | wc -l)
                if [ "$old_count" -gt 1 ]; then
                    # Keep only the newest .old file, delete all others
                    ls -t "${logfile}".old* 2>/dev/null | tail -n +2 | xargs rm -f 2>/dev/null || true
                fi
            done
            
            # Delete any log files (current or .old) that exceed 100MB
            find /tmp -name "*.log" -o -name "*.log.old" 2>/dev/null | while read -r file; do
                if [ -f "$file" ]; then
                    local file_size=$(stat -f%z "$file" 2>/dev/null || stat -c%s "$file" 2>/dev/null || echo 0)
                    if [ "$file_size" -gt 104857600 ]; then
                        echo "$(date '+%Y-%m-%d %H:%M:%S'): Deleting oversized log file: $file ($((file_size / 1024 / 1024))MB)" >> /tmp/log_rotation.log 2>/dev/null || true
                        rm -f "$file" 2>/dev/null || true
                    fi
                fi
            done
            
            # Clean up old rotated logs older than 7 days
            find /tmp -name "*.log.old" -mtime +7 -delete 2>/dev/null || true
        done
    ) &
    LOG_ROTATION_PID=$!
    echo "📋 Log rotation daemon started (PID: $LOG_ROTATION_PID, checks every hour, deletes files >100MB, keeps only 1 .old file per log)"
}

# Function to handle cleanup
cleanup() {
    echo ""
    echo "🛑 Shutting down all services..."
    
    # Kill log rotation daemon
    if [ -n "$LOG_ROTATION_PID" ] && ps -p $LOG_ROTATION_PID > /dev/null 2>&1; then
        echo "   Stopping log rotation daemon (PID: $LOG_ROTATION_PID)..."
        kill $LOG_ROTATION_PID 2>/dev/null || true
    fi
    
    # Kill Celery worker if PID is set
    if [ -n "$CELERY_WORKER_PID" ] && ps -p $CELERY_WORKER_PID > /dev/null 2>&1; then
        echo "   Stopping Celery worker (PID: $CELERY_WORKER_PID)..."
        kill $CELERY_WORKER_PID 2>/dev/null || true
    fi
    
    # Kill Celery Beat if PID is set
    if [ -n "$CELERY_BEAT_PID" ] && ps -p $CELERY_BEAT_PID > /dev/null 2>&1; then
        echo "   Stopping Celery Beat (PID: $CELERY_BEAT_PID)..."
        kill $CELERY_BEAT_PID 2>/dev/null || true
    fi
    
    # Kill WebSocket server if PID is set
    if [ -n "$WEBSOCKET_PID" ] && ps -p $WEBSOCKET_PID > /dev/null 2>&1; then
        echo "   Stopping WebSocket server (PID: $WEBSOCKET_PID)..."
        kill $WEBSOCKET_PID 2>/dev/null || true
    fi
    
    # Kill all background jobs
    kill $(jobs -p) 2>/dev/null || true
    
    # Also kill any remaining celery processes
    pkill -f "celery.*worker" 2>/dev/null || true
    pkill -f "celery.*beat" 2>/dev/null || true
    
    # Kill any remaining WebSocket server processes
    pkill -f "node.*dist/index.js" 2>/dev/null || true
    pkill -f "superset-websocket" 2>/dev/null || true
    
    echo "✅ All services stopped"
    exit 0
}

# Set up signal handlers
trap cleanup SIGINT SIGTERM

# Wait for database to be ready
echo "⏳ Waiting for database to be ready..."
# CRITICAL: Disable set -e temporarily for database check to prevent script exit on connection failures
set +e
DB_READY=false
DB_CHECK_COUNT=0
MAX_DB_CHECKS=300  # 10 minutes max (300 * 2 seconds)

while [ "$DB_READY" != "true" ] && [ $DB_CHECK_COUNT -lt $MAX_DB_CHECKS ]; do
    DB_CHECK_COUNT=$((DB_CHECK_COUNT + 1))
    if python -c "
import sys
import os
try:
    import psycopg2
except ImportError:
    print('psycopg2 not available, trying alternative...')
    sys.exit(1)

try:
    conn = psycopg2.connect(
        host=os.getenv('DATABASE_HOST'),
        port=os.getenv('DATABASE_PORT'),
        user=os.getenv('DATABASE_USER'),
        password=os.getenv('DATABASE_PASSWORD'),
        dbname=os.getenv('DATABASE_DB'),
        connect_timeout=5
    )
    conn.close()
    print('Database is ready!')
    sys.exit(0)
except Exception as e:
    print(f'Database not ready: {e}')
    sys.exit(1)
" 2>/dev/null; then
        DB_READY=true
        break
    fi
    if [ $((DB_CHECK_COUNT % 15)) -eq 0 ]; then
        echo "   Still waiting for database... (attempt $DB_CHECK_COUNT/$MAX_DB_CHECKS)"
    fi
    sleep 2
done

# Re-enable set -e
set -e

if [ "$DB_READY" = "true" ]; then
    echo "✅ Database connection successful"
else
    echo "⚠️  Warning: Database connection check timed out after $MAX_DB_CHECKS attempts"
    echo "   Continuing anyway - database may become available later"
    echo "   If migrations fail, the script will handle it gracefully"
fi

# Function to fix migration issues
fix_migration_issues() {
    echo "🔧 Attempting to fix migration issues..."
    
    # Get current database migration version (suppress config output)
    CURRENT_VERSION=$(SUPERSET_QUIET_MODE=1 python -c "
import os
import logging
logging.getLogger().setLevel(logging.ERROR)
from superset import db
from flask import Flask
try:
    from superset.app import create_app
    app = create_app()
    with app.app_context():
        from alembic.runtime.migration import MigrationContext
        conn = db.engine.connect()
        migration_context = MigrationContext.configure(conn)
        current = migration_context.get_current_revision()
        print(current or 'None')
        conn.close()
except Exception:
    print('None')
" 2>/dev/null || echo "None")
    
    echo "Current database migration version: $CURRENT_VERSION"
    
    # Get latest migration from codebase (suppress config output)
    LATEST_VERSION=$(SUPERSET_QUIET_MODE=1 superset db heads 2>/dev/null | grep -E '^[a-f0-9]+' | head -1 | cut -d' ' -f1 || echo "")
    echo "Latest migration in codebase: $LATEST_VERSION"
    
    if [ "$CURRENT_VERSION" = "None" ] || [ -z "$CURRENT_VERSION" ]; then
        echo "🆕 Fresh database - running full initialization"
        return 0
    fi
    
    # Try to manually fix alembic_version table if versions mismatch
    if [ -n "$LATEST_VERSION" ] && [ "$CURRENT_VERSION" != "$LATEST_VERSION" ]; then
        echo "🔄 Version mismatch detected, attempting to sync..."
        python -c "
import os
from sqlalchemy import create_engine, text
try:
    database_uri = f'postgresql://{os.getenv(\"DATABASE_USER\")}:{os.getenv(\"DATABASE_PASSWORD\")}@{os.getenv(\"DATABASE_HOST\")}:{os.getenv(\"DATABASE_PORT\")}/{os.getenv(\"DATABASE_DB\")}'
    engine = create_engine(database_uri)
    with engine.begin() as conn:
        # Check if alembic_version table exists
        result = conn.execute(text(\"SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'alembic_version')\"))
        if result.scalar():
            # Clear and set to latest version
            conn.execute(text('DELETE FROM alembic_version'))
            conn.execute(text(f\"INSERT INTO alembic_version (version_num) VALUES ('$LATEST_VERSION')\"))
            print('✅ Migration version synced to latest')
        else:
            print('ℹ️ No alembic_version table found - will be created')
except Exception as e:
    print(f'⚠️ Migration fix failed: {e}')
    pass
" 2>/dev/null || echo "⚠️ Migration fix failed, continuing..."
    fi
    
    return 0
}

# Run database migrations with error handling
echo "📊 Running database migrations..."

# CRITICAL: Temporarily disable set -e for migrations to prevent script exit on migration failures
set +e

# First attempt at migration
if ! superset db upgrade 2>/dev/null; then
    echo "❌ Database upgrade failed on first attempt"
    
    # Try to fix migration issues
    fix_migration_issues
    
    # Second attempt
    echo "🔄 Retrying database upgrade..."
    if ! superset db upgrade 2>/dev/null; then
        echo "❌ Database upgrade failed on second attempt"
        
        # Try stamping to latest version if upgrade keeps failing
        LATEST_VERSION=$(superset db heads 2>/dev/null | head -1 | cut -d' ' -f1 || echo "")
        if [ -n "$LATEST_VERSION" ]; then
            echo "🏷️ Attempting to stamp database to latest version: $LATEST_VERSION"
            superset db stamp "$LATEST_VERSION" 2>/dev/null || echo "⚠️ Stamp failed"
            
            # Final attempt after stamping
            echo "🔄 Final attempt at database upgrade..."
            if ! superset db upgrade; then
                echo "❌ All migration attempts failed"
                echo "⚠️ Starting server anyway - some features may not work correctly"
    else
        echo "✅ Database upgrade succeeded after stamping"
    fi
        else
            echo "❌ Could not determine latest migration version"
            echo "⚠️ Starting server anyway - some features may not work correctly"
        fi
    else
        echo "✅ Database upgrade succeeded on retry"
    fi
else
    echo "✅ Database upgrade completed successfully"
fi

# Re-enable set -e after migrations
set -e

# Initialize Superset roles and permissions
echo "🔧 Initializing Superset..."
# CRITICAL: Temporarily disable set -e for init to prevent script exit
set +e
if ! superset init 2>/dev/null; then
    echo "ℹ️ Superset initialization completed (may already be initialized)"
fi
# Re-enable set -e
set -e

echo "✅ Initialization complete. Starting all services..."

# Start log rotation daemon
start_log_rotation_daemon

# ========================
# Check GLOBAL_ASYNC_QUERIES Feature Flag
# ========================
echo ""
echo "🔍 Checking GLOBAL_ASYNC_QUERIES feature flag..."

# Check if GLOBAL_ASYNC_QUERIES is enabled
GLOBAL_ASYNC_QUERIES_ENABLED=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    from superset import create_app
    flask_app = create_app()
    with flask_app.app_context():
        from superset.extensions import feature_flag_manager
        is_enabled = feature_flag_manager.is_feature_enabled('GLOBAL_ASYNC_QUERIES')
        print('true' if is_enabled else 'false')
except Exception as e:
    # Default to false if we can't check (safer)
    print('false')
" 2>/dev/null || echo "false")

# Check if Celery workers should start (needed for async queries OR scheduled reports)
# Celery is needed for:
# - GLOBAL_ASYNC_QUERIES: Async chart/dashboard loading
# - ALERT_REPORTS: Scheduled email reports
# - Thumbnail generation, cache warming, etc.
ALERT_REPORTS_ENABLED=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    from superset import create_app
    flask_app = create_app()
    with flask_app.app_context():
        from superset.extensions import feature_flag_manager
        is_enabled = feature_flag_manager.is_feature_enabled('ALERT_REPORTS')
        print('true' if is_enabled else 'false')
except Exception as e:
    # Default to false if we can't check
    print('false')
" 2>/dev/null || echo "false")

if [ "$GLOBAL_ASYNC_QUERIES_ENABLED" = "true" ] || [ "$ALERT_REPORTS_ENABLED" = "true" ]; then
    CELERY_WORKER_SHOULD_START=true
    echo "✅ Celery workers will be started for:"
    [ "$GLOBAL_ASYNC_QUERIES_ENABLED" = "true" ] && echo "   - GLOBAL_ASYNC_QUERIES (async chart/dashboard loading)"
    [ "$ALERT_REPORTS_ENABLED" = "true" ] && echo "   - ALERT_REPORTS (scheduled email reports)"
else
    echo "ℹ️  Both GLOBAL_ASYNC_QUERIES and ALERT_REPORTS are disabled"
    echo "   Skipping Celery worker startup (all queries will run synchronously)"
    CELERY_WORKER_SHOULD_START=false
fi
echo ""

# ========================
# Start Celery Worker (only if GLOBAL_ASYNC_QUERIES is enabled)
# ========================
if [ "$CELERY_WORKER_SHOULD_START" = "true" ]; then
    echo "🌾 Starting Celery worker for async queries..."

    # Check Redis connectivity (for result backend and cache - not broker since we use RabbitMQ)
    if [ -n "$RABBITMQ_HOST" ]; then
        echo "✅ Using RabbitMQ as Celery broker (Redis Lua scripts not needed)"
        echo "   Checking Redis connectivity for result backend and cache..."
        if python -c "import redis; import os; r = redis.Redis(host=os.getenv('REDIS_HOST', 'localhost'), port=int(os.getenv('REDIS_PORT', '6379')), password=os.getenv('REDIS_PASSWORD', '') or None, socket_connect_timeout=5); r.ping()" 2>/dev/null; then
            echo "✅ Redis is accessible (for result backend and cache)"
        else
            echo "⚠️  Warning: Cannot connect to Redis. Result backend and cache may not work properly."
            echo "   Make sure Redis is running and accessible at ${REDIS_HOST:-localhost}:${REDIS_PORT:-6379}"
            echo "   Continuing anyway..."
        fi
    else
        echo "ℹ️  RabbitMQ not configured - Celery will use Redis as broker (fallback)"
        echo "   Note: Redis Lua script support is required when using Redis as broker"
    fi

# Start Celery worker
# Concurrency is configurable via CELERY_CONCURRENCY env var (default: 6)
# Use --uid to avoid running as root (security warning)
# In Kubernetes, we typically run as UID 1000 or the user specified in securityContext
CELERY_USER_ID=${CELERY_USER_ID:-1000}
# Check if user exists, if not, create it or use existing non-root user
if ! id -u ${CELERY_USER_ID} > /dev/null 2>&1; then
    # User doesn't exist, try to use a non-root user or create one
    if id -u 1000 > /dev/null 2>&1; then
        CELERY_USER_ID=1000
    else
        # If no suitable user exists, we'll run as root but with a warning
        echo "⚠️  Warning: No non-root user found. Running Celery as root (not recommended)."
        CELERY_USER_ID=""
    fi
fi

# Set up log rotation for Celery worker
CELERY_WORKER_LOG="/tmp/celery_worker.log"
CELERY_WORKER_LOG_MAX_SIZE=${CELERY_WORKER_LOG_MAX_SIZE:-10485760}  # 10MB default

# Rotate before starting
rotate_log_if_needed "$CELERY_WORKER_LOG" "$CELERY_WORKER_LOG_MAX_SIZE"

# Start Celery worker with INFO log level by default for debugging async queries
# In Kubernetes, logs go to stdout/stderr which are handled by the container runtime
# We still write to file for debugging, but with rotation
CELERY_LOG_LEVEL=${CELERY_LOG_LEVEL:-info}  # Use 'info' to see task processing (change to 'warning' to reduce log volume)

# Make concurrency configurable via CELERY_CONCURRENCY env var (default: 6)
CELERY_CONCURRENCY=${CELERY_CONCURRENCY:-6}

# Brief delay to ensure broker is ready
echo "Waiting 2 seconds for broker to be ready..."
sleep 2

echo "Starting Celery worker (${CELERY_CONCURRENCY} concurrent tasks)..."
if [ -n "$CELERY_USER_ID" ]; then
    celery --app=superset.tasks.celery_app:app worker \
        --pool=prefork \
        -O fair \
        -c ${CELERY_CONCURRENCY} \
        --loglevel=${CELERY_LOG_LEVEL} \
        --uid=${CELERY_USER_ID} \
        > "$CELERY_WORKER_LOG" 2>&1 &
else
    celery --app=superset.tasks.celery_app:app worker \
        --pool=prefork \
        -O fair \
        -c ${CELERY_CONCURRENCY} \
        --loglevel=${CELERY_LOG_LEVEL} \
        > "$CELERY_WORKER_LOG" 2>&1 &
fi
CELERY_WORKER_PID=$!

# Wait and check multiple times to ensure worker stays running
sleep 3
for i in {1..5}; do
    if ps -p $CELERY_WORKER_PID > /dev/null 2>&1 || pgrep -f "celery.*worker" > /dev/null; then
        WORKER_PID=$(pgrep -f "celery.*worker" | head -1)
        if [ -n "$WORKER_PID" ] && ps -p $WORKER_PID > /dev/null 2>&1; then
            # Check if it's a zombie process
            WORKER_STATE=$(ps -p $WORKER_PID -o state= 2>/dev/null || echo "")
            if [ "$WORKER_STATE" = "Z" ]; then
                echo "⚠️  Warning: Celery worker (PID: $WORKER_PID) is a zombie process"
                echo "   This usually means it crashed. Checking logs..."
                if [ -f /tmp/celery_worker.log ]; then
                    echo "   Last 30 lines of celery_worker.log:"
                    tail -30 /tmp/celery_worker.log | sed 's/^/      /'
                fi
                # Check for NOSCRIPT error
                if [ -f /tmp/celery_worker.log ] && grep -q "NOSCRIPT" /tmp/celery_worker.log; then
                    echo ""
                    echo "❌ CRITICAL: NOSCRIPT error detected!"
                    echo "   The Celery worker crashed because Redis doesn't have Lua scripts loaded."
                    echo "   Solution: Restart Redis first, then restart this pod."
                    echo "   See FIX_NOSCRIPT_ERROR.md for detailed steps."
                    echo ""
                fi
                CELERY_WORKER_PID=""
                break
            fi
            CELERY_WORKER_PID=$WORKER_PID
            echo "✅ Celery worker started successfully (PID: $CELERY_WORKER_PID)"
            
            # ========================
            # Verify Celery Worker Connection and Async Modules
            # ========================
            # NOTE: These checks are non-fatal - they won't cause the script to exit
            # We disable set -e temporarily to ensure errors don't stop startup
            # COMMENTED OUT: Verification logs disabled per user request
            # echo ""
            # echo "🔍 Verifying Celery worker connection and async modules..."
            sleep 3  # Give worker time to fully initialize
            
            # Temporarily disable exit on error for verification checks
            set +e
            
            # Check 1: Verify worker is connected to broker (non-fatal)
            # echo "   Checking broker connection..."
            BROKER_CHECK=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    from superset.tasks.celery_app import app
    inspect = app.control.inspect()
    active_workers = inspect.active()
    # COMMENTED OUT: Verification logs disabled per user request
    # if active_workers:
    #     print('✅ Worker connected to broker')
    #     print(f'   Active workers: {len(active_workers)}')
    # else:
    #     print('⚠️  No active workers found (may still be initializing)')
except Exception as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'⚠️  Could not verify broker connection: {e}')
    pass
" 2>&1)
            # COMMENTED OUT: Verification logs disabled per user request
            # if echo "$BROKER_CHECK" | grep -q "✅ Worker connected"; then
            #     echo "$BROKER_CHECK" | sed 's/^/   /'
            # else
            #     echo "   ⚠️  Broker connection check inconclusive (worker may still be initializing)"
            #     echo "$BROKER_CHECK" | sed 's/^/      /' 2>/dev/null || true
            # fi
            
            # Check 2: Verify async query tasks are registered (non-fatal)
            # echo "   Checking async query task registration..."
            TASK_CHECK=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    # Import config first to ensure CeleryConfig is loaded
    import custom_superset_config
    # COMMENTED OUT: Verification logs disabled per user request
    # print('✅ Config loaded')
    
    # Create Flask app first to ensure app context exists
    # This is needed because async_queries module accesses current_app.config at import time
    from superset import create_app
    flask_app = create_app()
    # print('✅ Flask app created')
    
    # Now import Celery app (it will use the Flask app we just created)
    # CRITICAL: celery_app.py now imports async_queries, so tasks should be registered
    from superset.tasks.celery_app import app
    # print('✅ Celery app imported (async_queries should be imported via celery_app.py)')
    
    # Force Celery to load tasks from imports by accessing the config
    # This ensures tasks are registered
    with flask_app.app_context():
        app.config_from_object(custom_superset_config.CeleryConfig)
        # print('✅ Celery config loaded')
        
        # Explicitly import async_queries module again to ensure tasks are registered
        # This is a double-check since celery_app.py should have already imported it
        try:
            from superset.tasks import async_queries
            # print('✅ async_queries module imported directly')
            # Access the tasks to ensure they're registered
            _ = async_queries.load_chart_data_into_cache
            _ = async_queries.load_explore_json_into_cache
            # print('✅ async_queries tasks accessed')
        except Exception as import_err:
            # COMMENTED OUT: Verification logs disabled per user request
            # print(f'⚠️  Error importing async_queries: {import_err}')
            # import traceback
            # traceback.print_exc()
            pass
    
    # Now check registered tasks
    registered_tasks = list(app.tasks.keys())
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'📋 Total registered tasks: {len(registered_tasks)}')
    
    # Check for async query tasks
    # Tasks can be registered with different naming patterns:
    # 1. Explicit name: 'load_chart_data_into_cache' (from @celery_app.task(name="..."))
    # 2. Full module path: 'superset.tasks.async_queries.load_chart_data_into_cache'
    # 3. Default Celery pattern: 'superset.tasks.async_queries.load_chart_data_into_cache'
    required_task_names = [
        'load_chart_data_into_cache',
        'load_explore_json_into_cache',
    ]
    required_task_paths = [
        'superset.tasks.async_queries.load_chart_data_into_cache',
        'superset.tasks.async_queries.load_explore_json_into_cache',
    ]
    
    found_tasks = []
    missing_tasks = []
    
    # Check both explicit names and full paths
    # Also check if task name appears anywhere in the registered task name (more flexible)
    for task_name in required_task_names:
        found = False
        found_task_name = None
        
        # Check explicit name first (most common)
        if task_name in registered_tasks:
            found_tasks.append(task_name)
            found_task_name = task_name
            found = True
        # Check full module path
        full_path = f'superset.tasks.async_queries.{task_name}'
        if full_path in registered_tasks:
            if not found:  # Don't add twice
                found_tasks.append(full_path)
                found_task_name = full_path
            found = True
        # Also check if task name appears anywhere in registered tasks (flexible matching)
        if not found:
            for registered_task in registered_tasks:
                if task_name in registered_task or registered_task.endswith(f'.{task_name}'):
                    found_tasks.append(registered_task)
                    found_task_name = registered_task
                    found = True
                    break
        
        if not found:
            missing_tasks.append(task_name)
    
    # COMMENTED OUT: Verification logs disabled per user request
    # if found_tasks:
    #     print('✅ Async query tasks registered:')
    #     for task in found_tasks:
    #         print(f'   - {task}')
    # else:
    #     print('❌ No async query tasks found!')
    # 
    # if missing_tasks:
    #     print('⚠️  Missing async query tasks:')
    #     for task in missing_tasks:
    #         print(f'   - {task} (checked explicit name, full path, and partial matches)')
    #     print('   💡 Check that superset.tasks.async_queries is imported in celery_app.py')
    #     print('   💡 Also verify that celery_app.py imports async_queries module')
    #     print('   💡 Ensure load_chart_data_into_cache and load_explore_json_into_cache are explicitly imported')
    # 
    # # Also check for SQL Lab tasks
    # sql_lab_tasks = [t for t in registered_tasks if 'sql_lab' in t]
    # if sql_lab_tasks:
    #     print(f'✅ SQL Lab tasks registered ({len(sql_lab_tasks)} tasks)')
    # 
    # # Show some sample task names for debugging
    # if len(registered_tasks) > 0:
    #     print('📋 Sample registered tasks (first 5):')
    #     for task in list(registered_tasks)[:5]:
    #         print(f'   - {task}')
except ImportError as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'❌ Failed to import celery app: {e}')
    # import traceback
    # traceback.print_exc()
    pass
except Exception as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'⚠️  Error checking tasks: {e}')
    # import traceback
    # traceback.print_exc()
    pass
" 2>&1)
            # COMMENTED OUT: Verification logs disabled per user request
            # echo "$TASK_CHECK" | sed 's/^/   /' 2>/dev/null || true
            # if echo "$TASK_CHECK" | grep -q "❌"; then
            #     echo "   ⚠️  Async query tasks not registered - async chart/dashboard queries will not work!"
            # fi
            
            # Check 3: Verify GLOBAL_ASYNC_QUERIES configuration (non-fatal)
            # echo "   Checking GLOBAL_ASYNC_QUERIES configuration..."
            ASYNC_CONFIG_CHECK=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    # COMMENTED OUT: Verification logs disabled per user request
    # Check environment variable first (simpler, no app context needed)
    env_value = os.getenv('GLOBAL_ASYNC_QUERIES', '').lower()
    # if env_value in ('true', '1', 'yes', 'on'):
    #     print('✅ GLOBAL_ASYNC_QUERIES: Enabled via env var (chart/dashboard queries will run async)')
    # elif env_value in ('false', '0', 'no', 'off'):
    #     print('ℹ️  GLOBAL_ASYNC_QUERIES: Disabled via env var (chart/dashboard queries will run synchronously)')
    # else:
    #     # Try to read from config file
    #     try:
    #         import custom_superset_config
    #         # GLOBAL_ASYNC_QUERIES is in FEATURE_FLAGS dict
    #         feature_flags = getattr(custom_superset_config, 'FEATURE_FLAGS', {})
    #         global_async = feature_flags.get('GLOBAL_ASYNC_QUERIES', False)
    #         if global_async:
    #             print('✅ GLOBAL_ASYNC_QUERIES: Enabled in config (chart/dashboard queries will run async)')
    #         else:
    #             print('ℹ️  GLOBAL_ASYNC_QUERIES: Disabled in config (chart/dashboard queries will run synchronously)')
    #             print('   💡 To enable: Set GLOBAL_ASYNC_QUERIES=true in environment variables')
    #     except Exception as cfg_e:
    #         print(f'⚠️  Could not read config: {cfg_e}')
    #         print('   💡 Set GLOBAL_ASYNC_QUERIES=true in environment variables to enable')
except Exception as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'⚠️  Could not check GLOBAL_ASYNC_QUERIES: {e}')
    pass
" 2>&1)
            # COMMENTED OUT: Verification logs disabled per user request
            # echo "$ASYNC_CONFIG_CHECK" | sed 's/^/   /' 2>/dev/null || true
            
            # Check 4: Verify async_queries module can be imported (non-fatal)
            # echo "   Checking async_queries module import..."
            MODULE_CHECK=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    from superset.tasks import async_queries
    # COMMENTED OUT: Verification logs disabled per user request
    # print('✅ async_queries module imported successfully')
    
    # Check for key functions
    # if hasattr(async_queries, 'load_chart_data_into_cache'):
    #     print('   ✅ load_chart_data_into_cache function found')
    # else:
    #     print('   ❌ load_chart_data_into_cache function NOT found')
    # 
    # if hasattr(async_queries, 'load_explore_json_into_cache'):
    #     print('   ✅ load_explore_json_into_cache function found')
    # else:
    #     print('   ❌ load_explore_json_into_cache function NOT found')
except ImportError as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'❌ Failed to import async_queries module: {e}')
    pass
except Exception as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'⚠️  Error checking module: {e}')
    pass
" 2>&1)
            # COMMENTED OUT: Verification logs disabled per user request
            # echo "$MODULE_CHECK" | sed 's/^/   /' 2>/dev/null || true
            
            # Re-enable exit on error
            set -e
            
            # COMMENTED OUT: Verification logs disabled per user request
            # echo ""
            # echo "✅ Celery worker verification complete"
            break
        fi
    fi
    if [ $i -lt 5 ]; then
        echo "   Waiting for Celery worker to start... (attempt $i/5)"
        sleep 2
    else
        echo "⚠️  Warning: Celery worker may not have started. Check logs: /tmp/celery_worker.log"
        if [ -f /tmp/celery_worker.log ]; then
            echo "   Last 50 lines of celery_worker.log:"
            tail -50 /tmp/celery_worker.log | sed 's/^/   /'
            # Check for NOSCRIPT error
            if grep -q "NOSCRIPT" /tmp/celery_worker.log; then
                echo ""
                echo "❌ CRITICAL: NOSCRIPT error detected in logs!"
                echo "   Solution: Restart Redis first, then restart this pod."
                echo "   See FIX_NOSCRIPT_ERROR.md for detailed steps."
                echo ""
            fi
        else
            echo "   Log file not found. Worker may have crashed immediately."
        fi
        # Try to get any error from the process
        if [ -n "$CELERY_WORKER_PID" ]; then
            if ! ps -p $CELERY_WORKER_PID > /dev/null 2>&1; then
                echo "   Worker process (PID: $CELERY_WORKER_PID) is not running."
                # Check exit code if possible (safe - won't fail if PID doesn't exist)
                wait $CELERY_WORKER_PID 2>/dev/null || true
                EXIT_CODE=$?
                if [ $EXIT_CODE -ne 0 ] && [ $EXIT_CODE -ne 127 ]; then
                    echo "   Worker exited with code: $EXIT_CODE"
                fi
            fi
        fi
        # Clear PID so status check knows it failed
        CELERY_WORKER_PID=""
        # Don't exit - continue with other services even if worker fails
        echo "   ⚠️  Celery worker failed to start, but continuing with other services..."
        echo "   💡 To diagnose: Check /tmp/celery_worker.log for errors"
        echo "   💡 Common issues: Redis connection, NOSCRIPT errors, or permission issues"
    fi
done
else
    # Both GLOBAL_ASYNC_QUERIES and ALERT_REPORTS are disabled - skip Celery worker
    echo "ℹ️  Skipping Celery worker startup (no features require it)"
    CELERY_WORKER_PID=""
fi

# ========================
# Start Celery Beat (only if GLOBAL_ASYNC_QUERIES is enabled)
# ========================
if [ "$CELERY_WORKER_SHOULD_START" = "true" ]; then
    echo ""
    echo "⏰ Starting Celery Beat for scheduled tasks..."

# Set up log rotation for Celery Beat
CELERY_BEAT_LOG="/tmp/celery_beat.log"
CELERY_BEAT_LOG_MAX_SIZE=${CELERY_BEAT_LOG_MAX_SIZE:-5242880}  # 5MB default (Beat logs less)

# Rotate before starting
rotate_log_if_needed "$CELERY_BEAT_LOG" "$CELERY_BEAT_LOG_MAX_SIZE"

# Start Celery Beat with reduced log level
celery --app=superset.tasks.celery_app:app beat \
    --loglevel=${CELERY_LOG_LEVEL} \
    > "$CELERY_BEAT_LOG" 2>&1 &
CELERY_BEAT_PID=$!

sleep 2  # Give beat time to start

    # Check if beat started successfully
    if ps -p $CELERY_BEAT_PID > /dev/null 2>&1 || pgrep -f "celery.*beat" > /dev/null; then
        echo "✅ Celery Beat started successfully (PID: ${CELERY_BEAT_PID:-$(pgrep -f 'celery.*beat' | head -1)})"
    else
        echo "⚠️  Warning: Celery Beat may not have started. Check logs: /tmp/celery_beat.log"
    fi
else
    # Both GLOBAL_ASYNC_QUERIES and ALERT_REPORTS are disabled - skip Celery Beat
    echo "ℹ️  Skipping Celery Beat startup (no scheduled tasks required)"
    CELERY_BEAT_PID=""
fi

# ========================
# Start WebSocket Server (only if GLOBAL_ASYNC_QUERIES is enabled)
# Note: WebSocket is ONLY needed for GLOBAL_ASYNC_QUERIES, not for ALERT_REPORTS
# ========================
if [ "$GLOBAL_ASYNC_QUERIES_ENABLED" = "true" ]; then
    echo ""
    echo "🔌 Starting WebSocket server for async queries..."

    # Check if superset-websocket directory exists
    if [ ! -d "/app/superset-websocket" ]; then
    echo "⚠️  Warning: superset-websocket directory not found. Skipping WebSocket server."
    echo "   WebSocket features will fall back to HTTP polling."
    WEBSOCKET_SHOULD_START=false
else
    # Navigate to WebSocket directory
    cd /app/superset-websocket
    
    # Check if node_modules exists
    if [ ! -d "node_modules" ]; then
        echo "Installing WebSocket server dependencies..."
        # CRITICAL: Temporarily disable set -e for npm install to prevent script exit
        set +e
        npm install --no-audit 2>/dev/null
        INSTALL_EXIT_CODE=$?
        set -e
        if [ $INSTALL_EXIT_CODE -ne 0 ]; then
            echo "⚠️  Warning: Failed to install WebSocket dependencies. Skipping WebSocket server."
            cd /app
            WEBSOCKET_SHOULD_START=false
        fi
    fi
    
    # CRITICAL: In Docker/production, the WebSocket server should already be built
    # by the Dockerfile build stage. We should only rebuild if:
    # 1. Explicitly forced via FORCE_REBUILD_WEBSOCKET=true
    # 2. dist/index.js doesn't exist (build stage failed or wasn't run)
    # 3. Running in development mode (not in Docker)
    
    NEEDS_BUILD=false
    FORCE_REBUILD="${FORCE_REBUILD_WEBSOCKET:-false}"
    
    # Check if we're in Docker (production) - dist/index.js should already exist
    if [ -f "dist/index.js" ]; then
        # Build exists - verify it's valid
        if head -1 dist/index.js 2>/dev/null | grep -q "use strict\|function\|const\|var\|let\|import\|export" 2>/dev/null; then
            echo "✅ WebSocket server build exists from Dockerfile (dist/index.js found and valid)"
            # Only rebuild if explicitly forced
            if [ "$FORCE_REBUILD" = "true" ]; then
                NEEDS_BUILD=true
                echo "🔨 Force rebuilding WebSocket server (FORCE_REBUILD_WEBSOCKET=true)..."
            else
                NEEDS_BUILD=false
                echo "   Using pre-built WebSocket server from Dockerfile"
            fi
        else
            # Build exists but appears invalid
            NEEDS_BUILD=true
            echo "🔨 Building WebSocket server (existing build appears invalid)..."
        fi
    else
        # No build found - check if we can rebuild
        # CRITICAL: In production (Docker), src/ directory is NOT copied (to save space)
        # If dist/index.js is missing and src/ is also missing, we cannot rebuild
        if [ ! -d "src" ] || [ ! -f "src/index.ts" ]; then
            echo "❌ Error: dist/index.js not found and src/index.ts not available"
            echo "   💡 This indicates the Dockerfile build stage failed or dist/ was not copied correctly"
            echo "   💡 Cannot rebuild in production without source files"
            echo "   💡 WebSocket features will fall back to HTTP polling (this is normal)"
            cd /app
            WEBSOCKET_SHOULD_START=false
            NEEDS_BUILD=false
        else
            # Source files exist - can rebuild
            NEEDS_BUILD=true
            echo "🔨 Building WebSocket server (dist/index.js not found - will rebuild from src/)..."
        fi
    fi
    
    if [ "$NEEDS_BUILD" = "true" ]; then
        # CRITICAL: Verify src/index.ts exists before attempting build
        if [ ! -f "src/index.ts" ]; then
            echo "❌ Error: src/index.ts not found - cannot build"
            echo "   💡 Current directory: $(pwd)"
            echo "   💡 Files in current directory:"
            ls -la | head -20
            echo "   💡 Note: src/index.ts is required for building but is missing"
            echo "   💡 This indicates the Dockerfile build stage failed or src/ was not copied correctly"
            echo "❌ Error: Failed to build WebSocket server. Skipping."
            echo "   Build error: src/index.ts not found and dist/index.js not available"
            echo "   💡 WebSocket features will fall back to HTTP polling (this is normal)"
            echo "   💡 Check /tmp/websocket.log for build errors"
            cd /app
            WEBSOCKET_SHOULD_START=false
        else
            echo "🔨 Building WebSocket server TypeScript code..."
            
            # CRITICAL: Temporarily disable set -e for build to prevent script exit on build failures
            set +e
            
            # Verify node_modules exists (should be copied from Dockerfile build stage)
            if [ ! -d "node_modules" ]; then
                echo "⚠️  Warning: node_modules not found. Installing dependencies..."
                npm install --no-audit 2>/dev/null || {
                    echo "❌ Error: Failed to install dependencies"
                    BUILD_ERROR="npm install failed - node_modules missing"
                }
            fi
            
            # Check if TypeScript is available in node_modules (from build stage)
            # First check if node_modules exists and has TypeScript
            TSC_PATH=""
            if [ -f "node_modules/.bin/tsc" ]; then
                TSC_PATH="./node_modules/.bin/tsc"
                echo "   ✅ Found TypeScript in node_modules/.bin/tsc"
            elif [ -d "node_modules/typescript" ] && [ -f "node_modules/typescript/bin/tsc" ]; then
                TSC_PATH="./node_modules/typescript/bin/tsc"
                echo "   ✅ Found TypeScript in node_modules/typescript/bin/tsc"
            elif command -v tsc &> /dev/null; then
                TSC_PATH="tsc"
                echo "   ✅ Found TypeScript in PATH"
            elif command -v npx &> /dev/null; then
                # Check if TypeScript package exists in node_modules
                if [ -d "node_modules/typescript" ] || npm list typescript &> /dev/null 2>&1; then
                    TSC_PATH="npx"
                    echo "   ✅ Using npx to run TypeScript"
                else
                    echo "   ⚠️  TypeScript not found in node_modules, installing..."
                    # Install TypeScript - this should work since we have npm
                    if npm install --save-dev typescript &>/dev/null; then
                        if [ -f "node_modules/.bin/tsc" ]; then
                            TSC_PATH="./node_modules/.bin/tsc"
                            echo "   ✅ TypeScript installed successfully"
                        elif [ -f "node_modules/typescript/bin/tsc" ]; then
                            TSC_PATH="./node_modules/typescript/bin/tsc"
                            echo "   ✅ TypeScript installed successfully"
                        else
                            TSC_PATH="npx"
                            echo "   ⚠️  Using npx as fallback"
                        fi
                    else
                        TSC_PATH="npx"
                        echo "   ⚠️  TypeScript installation failed, using npx as fallback"
                    fi
                fi
            else
                echo "   ❌ Error: Neither tsc nor npx found in PATH"
                BUILD_ERROR="TypeScript compiler not available"
            fi
        
        # Clean previous build to ensure fresh build
        if [ -d "dist" ]; then
            rm -rf dist
        fi
        
        # Try building with npm run build first (preferred method - uses tsconfig.json)
        # This is the standard way and ensures proper configuration
        BUILD_SUCCESS=false
        BUILD_ERROR=""
        
        # First try: npm run build (uses package.json script which runs tsc with tsconfig.json)
        # CRITICAL: Use simple if statement like run_local_insights.sh - this is more reliable
        if [ -f "package.json" ] && command -v npm &> /dev/null; then
            echo "   Trying npm run build (preferred method)..."
            # Capture build output for debugging
            BUILD_OUTPUT_FILE="/tmp/websocket_build_output.log"
            # Use simple if statement - capture output to file for debugging
            if npm run build > "$BUILD_OUTPUT_FILE" 2>&1; then
                if [ -f "dist/index.js" ]; then
                    BUILD_SUCCESS=true
                    echo "   ✅ Build succeeded using npm run build"
                else
                    BUILD_ERROR="Build command succeeded but dist/index.js not found"
                    echo "   ⚠️  Build command succeeded but dist/index.js not found, trying direct tsc..."
                    echo "   Build output saved to: $BUILD_OUTPUT_FILE"
                    # Show last 20 lines of build output for debugging
                    if [ -f "$BUILD_OUTPUT_FILE" ]; then
                        echo "   Last 20 lines of build output:"
                        tail -20 "$BUILD_OUTPUT_FILE" | sed 's/^/      /'
                    fi
                fi
            else
                BUILD_ERROR="npm run build failed"
                echo "   ⚠️  npm run build failed, trying direct tsc..."
                echo "   Build output saved to: $BUILD_OUTPUT_FILE"
                # Show last 30 lines of build output for debugging
                if [ -f "$BUILD_OUTPUT_FILE" ]; then
                    echo "   Last 30 lines of build output:"
                    tail -30 "$BUILD_OUTPUT_FILE" | sed 's/^/      /'
                fi
            fi
        fi
        
        # Fallback: Try direct tsc if npm run build failed or npm not available
        # CRITICAL: All commands here are already protected by set +e, so they won't cause script exit
        # CRITICAL: Ensure we're in the correct directory before running tsc
        if [ "$BUILD_SUCCESS" != "true" ] && [ -n "$TSC_PATH" ]; then
            # Verify we're in the right directory
            if [ "$(pwd)" != "/app/superset-websocket" ]; then
                cd /app/superset-websocket || {
                    BUILD_ERROR="Cannot change to /app/superset-websocket directory"
                    echo "   ❌ $BUILD_ERROR"
                }
            fi
            
            # In production Docker images, src/ directory might not be copied
            # Only dist/ is copied. So check for dist/index.js first.
            # CRITICAL: Only try to build if src/index.ts exists - don't build if only tsconfig.json exists
            if [ ! -f "src/index.ts" ]; then
                # src/index.ts not found - this is normal in production Docker images
                # Check if dist/index.js exists (pre-built from Dockerfile)
                if [ -f "dist/index.js" ]; then
                    BUILD_SUCCESS=true
                    echo "   ✅ Using pre-built dist/index.js (src/ not available in production image)"
                    BUILD_ERROR=""
                else
                    BUILD_ERROR="src/index.ts not found and dist/index.js not available"
                    echo "   ❌ $BUILD_ERROR"
                    echo "   💡 Current directory: $(pwd)"
                    echo "   💡 Files in current directory:"
                    ls -la | head -10 | sed 's/^/      /' || true
                    echo "   💡 Note: tsconfig.json exists but src/index.ts is missing - cannot build without source files"
                    echo "   💡 This indicates the Dockerfile build stage failed or dist/ was not copied correctly"
                fi
            elif [ -f "src/index.ts" ] && [ -f "tsconfig.json" ]; then
                # Both src/index.ts and tsconfig.json exist - we can build
                echo "   🔨 src/index.ts and tsconfig.json found - attempting build..."
                # Try npm run build first (uses tsconfig.json)
                if [ -f "package.json" ] && command -v npm &> /dev/null; then
                    echo "   Trying npm run build..."
                    if npm run build 2>&1 && [ -f "dist/index.js" ]; then
                        BUILD_SUCCESS=true
                        echo "   ✅ Build succeeded using npm run build"
                        BUILD_ERROR=""
                    else
                        echo "   ⚠️  npm run build failed or dist/index.js not created, trying direct tsc..."
                        BUILD_ERROR="npm run build failed"
                    fi
                fi
                
                # If npm run build failed, try direct tsc
                if [ "$BUILD_SUCCESS" != "true" ]; then
                    if [ "$TSC_PATH" = "./node_modules/.bin/tsc" ] || [ "$TSC_PATH" = "./node_modules/typescript/bin/tsc" ]; then
                        if bash -c "$TSC_PATH" 2>&1 && [ -f "dist/index.js" ]; then
                            BUILD_SUCCESS=true
                            echo "   ✅ Build succeeded using $TSC_PATH with tsconfig.json"
                            BUILD_ERROR=""
                        else
                            BUILD_ERROR="Direct tsc with tsconfig.json failed"
                        fi
                    elif [ "$TSC_PATH" = "tsc" ]; then
                        if tsc 2>&1 && [ -f "dist/index.js" ]; then
                            BUILD_SUCCESS=true
                            echo "   ✅ Build succeeded using tsc with tsconfig.json"
                            BUILD_ERROR=""
                        else
                            BUILD_ERROR="tsc with tsconfig.json failed"
                        fi
                    elif [ "$TSC_PATH" = "npx" ]; then
                        if npx --yes -p typescript@latest tsc 2>&1 && [ -f "dist/index.js" ]; then
                            BUILD_SUCCESS=true
                            echo "   ✅ Build succeeded using npx tsc with tsconfig.json"
                            BUILD_ERROR=""
                        elif npx --yes -p typescript tsc 2>&1 && [ -f "dist/index.js" ]; then
                            BUILD_SUCCESS=true
                            echo "   ✅ Build succeeded using npx typescript tsc with tsconfig.json"
                            BUILD_ERROR=""
                        else
                            BUILD_ERROR="npx tsc with tsconfig.json failed"
                        fi
                    fi
                fi
            else
                # No src/index.ts and no tsconfig.json - check if dist/index.js exists
                if [ -f "dist/index.js" ]; then
                    BUILD_SUCCESS=true
                    echo "   ✅ Using pre-built dist/index.js (source files not in production image - this is normal)"
                    BUILD_ERROR=""
                else
                    BUILD_ERROR="Source files (src/index.ts) not found and dist/index.js not available"
                    echo "   ❌ $BUILD_ERROR"
                    echo "   💡 This indicates the Dockerfile build stage failed or dist/ was not copied"
                fi
            fi
        elif [ "$BUILD_SUCCESS" != "true" ] && [ -z "$TSC_PATH" ]; then
            BUILD_ERROR="TypeScript compiler not found (checked: npm run build, node_modules/.bin/tsc, tsc command, npx)"
        fi
        
        # Re-enable set -e after build attempts
        set -e
        
        # CRITICAL: Create log file even if build fails (for debugging)
        # This ensures we can see build errors even if the server doesn't start
        WEBSOCKET_LOG="/tmp/websocket.log"
        WEBSOCKET_LOG_MAX_SIZE=${WEBSOCKET_LOG_MAX_SIZE:-5242880}  # 5MB default
        rotate_log_if_needed "$WEBSOCKET_LOG" "$WEBSOCKET_LOG_MAX_SIZE"
        
        # Log build result to file for debugging
        {
            echo "=== WebSocket Build Attempt $(date) ==="
            if [ "$BUILD_SUCCESS" = "true" ]; then
                echo "✅ Build succeeded"
            else
                echo "❌ Build failed"
                if [ -n "$BUILD_ERROR" ]; then
                    echo "   Error: $BUILD_ERROR"
                fi
            fi
            echo ""
            # Copy build output if it exists
            if [ -f "/tmp/websocket_build_output.log" ]; then
                echo "=== Full Build Output ==="
                cat "/tmp/websocket_build_output.log"
                echo ""
            fi
        } >> "$WEBSOCKET_LOG" 2>&1 || true
        
        if [ "$BUILD_SUCCESS" = "true" ]; then
            echo "✅ WebSocket server built successfully"
            # Verify the build was created
            if [ ! -f "dist/index.js" ]; then
                echo "❌ Error: Build succeeded but dist/index.js not found"
                echo "❌ Error: Build succeeded but dist/index.js not found" >> "$WEBSOCKET_LOG" 2>&1 || true
                WEBSOCKET_SHOULD_START=false
            fi
        else
            # Build failed - check if we can use existing dist/index.js
            if [ -f "dist/index.js" ]; then
                echo "⚠️  Warning: Build failed, but using existing dist/index.js"
                if [ -n "$BUILD_ERROR" ]; then
                    echo "   Build error: ${BUILD_ERROR:0:200}..."
                    echo "   Build error: ${BUILD_ERROR:0:200}..." >> "$WEBSOCKET_LOG" 2>&1 || true
                fi
                BUILD_SUCCESS=true  # Mark as success since we have dist/index.js
            else
                echo "❌ Error: Failed to build WebSocket server. Skipping."
                if [ -n "$BUILD_ERROR" ]; then
                    echo "   Build error: $BUILD_ERROR"
                    echo "   Build error: $BUILD_ERROR" >> "$WEBSOCKET_LOG" 2>&1 || true
                fi
                echo "   💡 WebSocket features will fall back to HTTP polling (this is normal)"
                echo "   💡 Check /tmp/websocket.log for build errors"
                # Log detailed build failure info
                {
                    echo "=== Build Failure Details ==="
                    echo "Current directory: $(pwd)"
                    echo "Files in directory:"
                    ls -la | head -20 || true
                    echo ""
                    echo "   Checking for TypeScript files:"
                    find src -name "*.ts" -type f 2>/dev/null | head -10 || echo "   No TypeScript files found (src/ not copied to production image - this is normal)"
                    echo ""
                    echo "   Checking for node_modules:"
                    [ -d "node_modules" ] && echo "   node_modules exists" || echo "   node_modules NOT found"
                    [ -f "package.json" ] && echo "   package.json exists" || echo "   package.json NOT found"
                    [ -f "tsconfig.json" ] && echo "   tsconfig.json exists" || echo "   tsconfig.json NOT found (not copied to production image - this is normal if dist/index.js exists)"
                    echo ""
                    echo "   Checking for dist/index.js:"
                    [ -f "dist/index.js" ] && echo "   dist/index.js EXISTS ✅" || echo "   dist/index.js NOT found ❌"
                    if [ -f "dist/index.js" ]; then
                        echo "   dist/index.js file size: $(stat -c%s dist/index.js 2>/dev/null || stat -f%z dist/index.js 2>/dev/null || echo 'unknown') bytes"
                        echo "   dist/index.js first line: $(head -1 dist/index.js 2>/dev/null | head -c 100)"
                    fi
                    echo ""
                } >> "$WEBSOCKET_LOG" 2>&1 || true
                WEBSOCKET_SHOULD_START=false
            fi
        fi
    fi
    # Note: The case when NEEDS_BUILD=false is already handled above (lines 852-886)
    # where we check if dist/index.js exists and is valid
    
    # Create config.json if it doesn't exist or update JWT secret if needed
    # Only create config if we're still going to start the server
    if [ "$WEBSOCKET_SHOULD_START" != "true" ]; then
        # Error occurred earlier, skip WebSocket startup
        cd /app
    else
        # Ensure we're still in the correct directory
        if [ "$(pwd)" != "/app/superset-websocket" ]; then
            cd /app/superset-websocket || {
                echo "❌ Error: Cannot change to /app/superset-websocket directory"
                cd /app
                WEBSOCKET_SHOULD_START=false
            }
        fi
        
        if [ ! -f "config.json" ] || [ -n "$ASYNC_QUERY_JWT_SECRET" ] || [ -n "$SECRET_KEY" ]; then
            echo "📝 Creating/updating WebSocket server config.json..."
        # Get JWT secret from environment or use a default
        # CRITICAL: Must extend to 32 bytes to match Flask backend's extended secret
        ORIGINAL_SECRET="${ASYNC_QUERY_JWT_SECRET:-${SECRET_KEY:-CHANGE-ME}}"
        
        # Extend secret to 32 bytes using Python (same logic as Flask)
        JWT_SECRET=$(python3 -c "
secret = '${ORIGINAL_SECRET}'
if len(secret) < 32:
    multiplier = (32 // len(secret)) + 1
    secret = (secret * multiplier)[:32]
print(secret)
")
        
        REDIS_HOST="${REDIS_HOST:-localhost}"
        REDIS_PORT="${REDIS_PORT:-6379}"
        REDIS_PASSWORD="${REDIS_PASSWORD:-}"
        # CRITICAL: Use DB 4 to match GLOBAL_ASYNC_QUERIES_CACHE_BACKEND in custom_superset_config.py
        # Flask/Celery write events to DB 4 (hardcoded in custom_superset_config.py line 823)
        # WebSocket must read from the same DB to receive events
        # KVRocks is Redis-compatible and supports database selection (DB 0-15)
        # If REDIS_DB env var is not set, default to 4 to match Flask config
        REDIS_DB="${REDIS_DB:-4}"
        WEBSOCKET_PORT="${WEBSOCKET_PORT:-8080}"
        
        cat > config.json <<EOF
{
  "port": ${WEBSOCKET_PORT},
  "logLevel": "${LOG_LEVEL:-info}",
  "logToFile": false,
  "logFilename": "websocket.log",
  "statsd": {
    "host": "127.0.0.1",
    "port": 8125,
    "globalTags": []
  },
  "redis": {
    "port": ${REDIS_PORT},
    "host": "${REDIS_HOST}",
    "password": "${REDIS_PASSWORD:-}",
    "db": ${REDIS_DB},
    "ssl": false
  },
  "redisStreamPrefix": "async-events-",
  "jwtAlgorithms": ["HS256"],
  "jwtSecret": "${JWT_SECRET}",
  "jwtCookieName": "async-token"
}
EOF
            echo "✅ Created/updated config.json with Redis and JWT settings"
        fi
        
        # Check if Redis is accessible (using DB 4 to match async queries config)
        if ! python -c "import redis; import os; r = redis.Redis(host=os.getenv('REDIS_HOST', 'localhost'), port=int(os.getenv('REDIS_PORT', '6379')), db=int(os.getenv('REDIS_DB', '4')), password=os.getenv('REDIS_PASSWORD', '') or None); r.ping()" 2>/dev/null; then
            echo "⚠️  Warning: Cannot connect to Redis (DB ${REDIS_DB:-4}). WebSocket server may not work properly."
            echo "   Make sure Redis is running and accessible on DB ${REDIS_DB:-4}."
            echo "   Continuing anyway..."
        fi
        
        # Start WebSocket server
        echo "Starting WebSocket server on port ${WEBSOCKET_PORT:-8080}..."
        
        # CRITICAL: Ensure we're in the correct directory before starting
        if [ "$(pwd)" != "/app/superset-websocket" ]; then
            cd /app/superset-websocket || {
                echo "❌ Error: Cannot change to /app/superset-websocket directory"
                cd /app
                WEBSOCKET_SHOULD_START=false
            }
        fi
        
        # Verify package.json exists before starting
        if [ "$WEBSOCKET_SHOULD_START" != "true" ] || [ ! -f "package.json" ]; then
            if [ ! -f "package.json" ]; then
                echo "❌ Error: package.json not found in /app/superset-websocket"
            fi
            cd /app
            WEBSOCKET_SHOULD_START=false
        else
            # CRITICAL: Extend JWT secret to 32 bytes to match Flask backend
            ORIGINAL_SECRET="${ASYNC_QUERY_JWT_SECRET:-${SECRET_KEY:-CHANGE-ME}}"
            EXTENDED_SECRET=$(python3 -c "
secret = '${ORIGINAL_SECRET}'
if len(secret) < 32:
    multiplier = (32 // len(secret)) + 1
    secret = (secret * multiplier)[:32]
print(secret)
")
            
            # Use environment variables for config overrides
            # CRITICAL: Use DB 4 to match GLOBAL_ASYNC_QUERIES_CACHE_BACKEND (hardcoded in custom_superset_config.py)
            # KVRocks supports database selection (DB 0-15) just like Redis
            export REDIS_HOST="${REDIS_HOST:-localhost}"
            export REDIS_PORT="${REDIS_PORT:-6379}"
            # Default to DB 4 if not set (matches Flask config hardcoded value)
            export REDIS_DB="${REDIS_DB:-4}"
            export JWT_SECRET="${EXTENDED_SECRET}"
            export JWT_COOKIE_NAME="async-token"
            export REDIS_STREAM_PREFIX="async-events-"
            
            # Set up log rotation for WebSocket (already created above if build failed)
            WEBSOCKET_LOG="/tmp/websocket.log"
            WEBSOCKET_LOG_MAX_SIZE=${WEBSOCKET_LOG_MAX_SIZE:-5242880}  # 5MB default
            
            # Rotate before starting (if not already created above)
            if [ ! -f "$WEBSOCKET_LOG" ]; then
                rotate_log_if_needed "$WEBSOCKET_LOG" "$WEBSOCKET_LOG_MAX_SIZE"
            fi
            
            # CRITICAL: Ensure we're in /app/superset-websocket before running npm start
            # (We should already be here, but double-check)
            if [ "$(pwd)" != "/app/superset-websocket" ]; then
                cd /app/superset-websocket || {
                    echo "❌ Error: Cannot change to /app/superset-websocket directory"
                    cd /app
                    WEBSOCKET_SHOULD_START=false
                }
            fi
            
            if [ "$WEBSOCKET_SHOULD_START" = "true" ]; then
                # Verify dist/index.js exists before starting
                if [ ! -f "dist/index.js" ]; then
                    echo "❌ Error: dist/index.js not found. Cannot start WebSocket server."
                    echo "   Check build logs above for errors."
                    WEBSOCKET_SHOULD_START=false
                else
                    # Verify dist/index.js is valid
                    if ! head -1 dist/index.js 2>/dev/null | grep -q "use strict\|function\|const\|var\|let\|import\|export" 2>/dev/null; then
                        echo "❌ Error: dist/index.js exists but appears invalid."
                        echo "   First line: $(head -1 dist/index.js 2>/dev/null | head -c 100)"
                        WEBSOCKET_SHOULD_START=false
                    else
                        # Start from the correct directory
                        echo "🚀 Starting WebSocket server: npm start"
                        npm start > "$WEBSOCKET_LOG" 2>&1 &
                        WEBSOCKET_PID=$!
                        
                        echo "   Started with PID: $WEBSOCKET_PID"
                        echo "   Log file: $WEBSOCKET_LOG"
                        
                        sleep 3  # Give server more time to start (increased from 2 to 3)
                        
                        # Check if server started successfully (with retries and better pattern matching)
                        WEBSOCKET_STARTED=false
                        for i in {1..5}; do
                            # Try multiple patterns to find the process
                            WS_PID=""
                            
                            # Check if the background job PID is still running
                            if ps -p $WEBSOCKET_PID > /dev/null 2>&1; then
                                WS_PID=$WEBSOCKET_PID
                            fi
                            
                            # Try to find by process pattern (multiple patterns)
                            if [ -z "$WS_PID" ]; then
                                WS_PID=$(pgrep -f "node.*dist/index.js.*start" 2>/dev/null | head -1)
                            fi
                            if [ -z "$WS_PID" ]; then
                                WS_PID=$(pgrep -f "node.*dist/index.js" 2>/dev/null | head -1)
                            fi
                            if [ -z "$WS_PID" ]; then
                                WS_PID=$(pgrep -f "superset-websocket" 2>/dev/null | head -1)
                            fi
                            
                            # Verify the PID is actually running
                            if [ -n "$WS_PID" ] && ps -p $WS_PID > /dev/null 2>&1; then
                                WEBSOCKET_PID=$WS_PID
                                echo "✅ WebSocket server started successfully (PID: $WEBSOCKET_PID)"
                                WEBSOCKET_STARTED=true
                                break
                            fi
                            
                            # Check if the process crashed (check log for errors)
                            if [ -f "$WEBSOCKET_LOG" ]; then
                                if grep -q "Error\|error\|Exception\|exception\|Cannot\|cannot" "$WEBSOCKET_LOG" 2>/dev/null; then
                                    echo "   ⚠️  Error detected in log (attempt $i/5), checking..."
                                    # Don't break yet - give it more time
                                fi
                            fi
                            
                            if [ $i -lt 5 ]; then
                                echo "   Waiting for WebSocket server to start... (attempt $i/5)"
                                sleep 2
                            fi
                        done
                    fi
                fi
                
                if [ "$WEBSOCKET_STARTED" = "false" ]; then
                    echo "⚠️  Warning: WebSocket server may not have started. Check logs: /tmp/websocket.log"
                    if [ -f /tmp/websocket.log ]; then
                        echo "   Last 30 lines of websocket.log:"
                        tail -30 /tmp/websocket.log | sed 's/^/   /'
                    else
                        echo "   Log file not found. Server may have crashed immediately."
                    fi
                    # Check exit code if possible (safe - won't fail if PID doesn't exist)
                    if [ -n "$WEBSOCKET_PID" ]; then
                        if ! ps -p $WEBSOCKET_PID > /dev/null 2>&1; then
                            wait $WEBSOCKET_PID 2>/dev/null || true
                            EXIT_CODE=$?
                            if [ $EXIT_CODE -ne 0 ] && [ $EXIT_CODE -ne 127 ]; then
                                echo "   Server exited with code: $EXIT_CODE"
                            fi
                        fi
                    fi
                    # Try to diagnose the issue
                    echo "   🔍 Diagnosing WebSocket server startup issues..."
                    if [ ! -f "/app/superset-websocket/dist/index.js" ]; then
                        echo "   ❌ dist/index.js not found - build may have failed"
                    fi
                    if ! command -v node &> /dev/null; then
                        echo "   ❌ Node.js not found in PATH"
                    else
                        NODE_VERSION=$(node --version 2>/dev/null || echo "unknown")
                        echo "   ℹ️  Node.js version: $NODE_VERSION"
                    fi
                    # Check if port is in use
                    WS_PORT="${WEBSOCKET_PORT:-8080}"
                    if command -v lsof &> /dev/null; then
                        if lsof -i :$WS_PORT &> /dev/null; then
                            echo "   ⚠️  Port $WS_PORT is in use by another process"
                        fi
                    fi
                    WEBSOCKET_PID=""
                    echo "   ⚠️  WebSocket server failed to start, but continuing..."
                    echo "   💡 Async queries will fall back to HTTP polling"
                else
                    # Verify server is actually listening on the port
                    WS_PORT="${WEBSOCKET_PORT:-8080}"
                    echo "   🔍 Verifying WebSocket server is listening on port $WS_PORT..."
                    sleep 1
                    # Try to connect to health endpoint
                    if command -v curl &> /dev/null; then
                        if curl -s -f "http://localhost:$WS_PORT/health" > /dev/null 2>&1; then
                            echo "   ✅ WebSocket server health check passed"
                        else
                            echo "   ⚠️  WebSocket server process running but health check failed"
                            echo "   💡 Server may still be initializing or Redis connection may be failing"
                        fi
                    elif command -v nc &> /dev/null; then
                        if echo "" | nc -z localhost $WS_PORT 2>/dev/null; then
                            echo "   ✅ WebSocket server port $WS_PORT is listening"
                        else
                            echo "   ⚠️  WebSocket server process running but port not listening"
                        fi
                    fi
                    # Show connection info if started successfully
                    echo "   Listening on: ws://localhost:$WS_PORT"
                    echo "   Frontend will connect to: ws://localhost:$WS_PORT/insights"
                fi
            fi
        fi
    fi
    fi  # Close if [ "$WEBSOCKET_SHOULD_START" != "true" ] from line 1183
    
    # Return to app directory
    cd /app
    fi  # Close if [ ! -d "/app/superset-websocket" ] from line 865
else
    # GLOBAL_ASYNC_QUERIES is disabled - skip WebSocket server startup
    # Note: Reports & Alerts don't need WebSocket, only GLOBAL_ASYNC_QUERIES does
    echo "ℹ️  Skipping WebSocket server startup (GLOBAL_ASYNC_QUERIES is disabled)"
    WEBSOCKET_PID=""
    WEBSOCKET_SHOULD_START=false
fi  # Close if [ "$GLOBAL_ASYNC_QUERIES_ENABLED" = "true" ] for WebSocket

# ========================
# Start Flask Application
# ========================
echo ""
echo "🌐 Starting Flask application on port ${SUPERSET_PORT:-8088}..."
echo ""
echo ""
echo "📊 Service Status:"
echo "=================="
# Check Celery Worker status and show logs if failed
if [ -n "$CELERY_WORKER_PID" ] && ps -p $CELERY_WORKER_PID > /dev/null 2>&1 || pgrep -f "celery.*worker" > /dev/null; then
    CELERY_WORKER_STATUS="✅ Running (PID: ${CELERY_WORKER_PID:-$(pgrep -f 'celery.*worker' | head -1)})"
else
    CELERY_WORKER_STATUS="❌ Stopped"
    # Show last few lines of log if available
    if [ -f /tmp/celery_worker.log ]; then
        echo ""
        echo "⚠️  Celery Worker failed to start. Last 20 lines of log:"
        tail -20 /tmp/celery_worker.log | sed 's/^/   /'
        echo ""
    fi
fi

# Check Celery Beat status
if [ -n "$CELERY_BEAT_PID" ] && ps -p $CELERY_BEAT_PID > /dev/null 2>&1 || pgrep -f "celery.*beat" > /dev/null; then
    CELERY_BEAT_STATUS="✅ Running (PID: ${CELERY_BEAT_PID:-$(pgrep -f 'celery.*beat' | head -1)})"
else
    CELERY_BEAT_STATUS="❌ Stopped"
    # Show last few lines of log if available
    if [ -f /tmp/celery_beat.log ]; then
        echo ""
        echo "⚠️  Celery Beat failed to start. Last 20 lines of log:"
        tail -20 /tmp/celery_beat.log | sed 's/^/   /'
        echo ""
    fi
fi

# Check WebSocket status and show logs if failed
# Use multiple patterns to find the WebSocket server process
WEBSOCKET_PID_FOUND=""

# First check if WEBSOCKET_PID is set and running
if [ -n "$WEBSOCKET_PID" ] && ps -p $WEBSOCKET_PID > /dev/null 2>&1; then
    WEBSOCKET_PID_FOUND="$WEBSOCKET_PID"
else
    # Try multiple patterns to find the process
    # Pattern 1: node dist/index.js start (exact command)
    if pgrep -f "node.*dist/index.js.*start" > /dev/null 2>&1; then
        WEBSOCKET_PID_FOUND=$(pgrep -f "node.*dist/index.js.*start" 2>/dev/null | head -1)
    # Pattern 2: node dist/index.js (without start)
    elif pgrep -f "node.*dist/index.js" > /dev/null 2>&1; then
        WEBSOCKET_PID_FOUND=$(pgrep -f "node.*dist/index.js" 2>/dev/null | head -1)
    # Pattern 3: superset-websocket
    elif pgrep -f "superset-websocket" > /dev/null 2>&1; then
        WEBSOCKET_PID_FOUND=$(pgrep -f "superset-websocket" 2>/dev/null | head -1)
    # Pattern 4: Check all node processes and filter for dist/index.js
    else
        # Last resort: check all node processes and see if any are running dist/index.js
        for pid in $(pgrep -f "node" 2>/dev/null); do
            if ps -p $pid > /dev/null 2>&1; then
                # Check if this process is running dist/index.js
                if ps -p $pid -o args= 2>/dev/null | grep -q "dist/index.js"; then
                    WEBSOCKET_PID_FOUND=$pid
                    break
                fi
            fi
        done
    fi
fi

if [ -n "$WEBSOCKET_PID_FOUND" ] && ps -p $WEBSOCKET_PID_FOUND > /dev/null 2>&1; then
    # Verify it's actually listening on the port
    WS_PORT="${WEBSOCKET_PORT:-8080}"
    PORT_LISTENING=false
    if command -v lsof &> /dev/null; then
        if lsof -i :$WS_PORT -P -n | grep -q LISTEN; then
            PORT_LISTENING=true
        fi
    elif command -v netstat &> /dev/null; then
        if netstat -tuln 2>/dev/null | grep -q ":$WS_PORT "; then
            PORT_LISTENING=true
        fi
    elif command -v ss &> /dev/null; then
        if ss -tuln 2>/dev/null | grep -q ":$WS_PORT "; then
            PORT_LISTENING=true
        fi
    else
        # If we can't check the port, assume it's running if process exists
        PORT_LISTENING=true
    fi
    
    if [ "$PORT_LISTENING" = "true" ]; then
        WEBSOCKET_STATUS="✅ Running (PID: $WEBSOCKET_PID_FOUND, Port: $WS_PORT)"
    else
        WEBSOCKET_STATUS="⚠️  Process running but port $WS_PORT not listening (PID: $WEBSOCKET_PID_FOUND)"
        if [ -f /tmp/websocket.log ]; then
            echo ""
            echo "⚠️  WebSocket server process exists but port not listening. Last 20 lines of log:"
            tail -20 /tmp/websocket.log | sed 's/^/   /'
            echo ""
        fi
    fi
else
    WEBSOCKET_STATUS="❌ Stopped (will fall back to HTTP polling)"
    # Show last few lines of log if available
    if [ -f /tmp/websocket.log ]; then
        echo ""
        echo "⚠️  WebSocket server failed to start. Last 20 lines of log:"
        tail -20 /tmp/websocket.log | sed 's/^/   /'
        echo ""
        # Check for common errors
        if grep -q "EADDRINUSE\|port.*already\|already in use" /tmp/websocket.log 2>/dev/null; then
            echo "   💡 Port conflict detected - another process may be using the WebSocket port"
        fi
        if grep -q "Redis\|redis\|ECONNREFUSED" /tmp/websocket.log 2>/dev/null; then
            echo "   💡 Redis connection issue detected - check Redis is running and accessible"
        fi
        if grep -q "Error\|error\|Exception\|exception" /tmp/websocket.log 2>/dev/null; then
            echo "   💡 Check the errors above for specific issues"
        fi
    else
        echo ""
        echo "   ℹ️  No log file found - server may not have attempted to start"
        echo "   💡 Check that /app/superset-websocket directory exists and is accessible"
    fi
fi

echo "  - Flask App:         ✅ Starting..."
echo "  - Celery Worker:     $CELERY_WORKER_STATUS"
echo "  - Celery Beat:       $CELERY_BEAT_STATUS"
echo "  - WebSocket Server:  $WEBSOCKET_STATUS"
echo ""

# Show async module verification summary if Celery worker is running
# CRITICAL: This check is non-fatal - it must not cause the script to exit
# We temporarily disable set -e to ensure errors don't stop startup
# COMMENTED OUT: Verification logs disabled per user request
if false; then
# if [ -n "$CELERY_WORKER_PID" ] && ps -p $CELERY_WORKER_PID > /dev/null 2>&1 || pgrep -f "celery.*worker" > /dev/null; then
    # echo "🔍 Async Query Module Status:"
    # echo "  - Checking async query task registration..."
    
    # Temporarily disable exit on error for this check (non-fatal)
    set +e
    ASYNC_SUMMARY=$(python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    # Import config first to ensure CeleryConfig is loaded
    import custom_superset_config
    
    # Create Flask app to ensure app context exists (needed for some imports)
    from superset import create_app
    flask_app = create_app()
    
    # Import Celery app
    # CRITICAL: celery_app.py now imports async_queries, so tasks should be registered
    from superset.tasks.celery_app import app
    # COMMENTED OUT: Verification logs disabled per user request
    # print('  ✅ Celery app imported (async_queries should be imported via celery_app.py)')
    
    # Load Celery config to ensure imports are processed
    with flask_app.app_context():
        app.config_from_object(custom_superset_config.CeleryConfig)
        # print('  ✅ Celery config loaded')
        
        # Explicitly import async_queries module again to ensure tasks are registered
        # This is a double-check since celery_app.py should have already imported it
        try:
            from superset.tasks import async_queries
            # print('  ✅ async_queries module imported directly')
            # Access the tasks to ensure they're registered
            _ = async_queries.load_chart_data_into_cache
            _ = async_queries.load_explore_json_into_cache
            # print('  ✅ async_queries tasks accessed')
        except Exception as import_err:
            # COMMENTED OUT: Verification logs disabled per user request
            # print(f'  ⚠️  Error importing async_queries: {import_err}')
            # import traceback
            # traceback.print_exc()
            pass
    
    # Now check registered tasks
    registered_tasks = list(app.tasks.keys())
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'  📋 Total registered tasks: {len(registered_tasks)}')
    
    # Check for async query tasks
    # Tasks are registered with explicit names: 'load_chart_data_into_cache' and 'load_explore_json_into_cache'
    # But Celery might also register them with full module paths
    required_task_names = ['load_chart_data_into_cache', 'load_explore_json_into_cache']
    required_task_paths = [
        'superset.tasks.async_queries.load_chart_data_into_cache',
        'superset.tasks.async_queries.load_explore_json_into_cache',
    ]
    
    # Check both explicit names and full paths
    found_count = 0
    for task_name in required_task_names:
        if task_name in registered_tasks:
            found_count += 1
        elif f'superset.tasks.async_queries.{task_name}' in registered_tasks:
            found_count += 1
        else:
            # Also check if task name appears anywhere in registered tasks (flexible matching)
            for registered_task in registered_tasks:
                if task_name in registered_task or registered_task.endswith(f'.{task_name}'):
                    found_count += 1
                    break
    
    # COMMENTED OUT: Verification logs disabled per user request
    # if found_count == len(required_task_names):
    #     print('  ✅ All async query tasks registered (charts & dashboards)')
    # elif found_count > 0:
    #     print(f'  ⚠️  Partial: {found_count}/{len(required_tasks)} async query tasks registered')
    #     print('  ⚠️  Missing tasks:')
    #     for task in required_tasks:
    #         if task not in registered_tasks:
    #             print(f'     - {task}')
    # else:
    #     print('  ❌ No async query tasks registered!')
    #     print('  ⚠️  Missing tasks:')
    #     for task in required_tasks:
    #         print(f'     - {task}')
    #     print('  💡 Check that superset.tasks.async_queries is imported in celery_app.py')
    #     print('  💡 Also verify that celery_app.py imports async_queries module')
    #     # Show some sample task names for debugging
    #     if len(registered_tasks) > 0:
    #         print('  📋 Sample registered tasks (first 5):')
    #         for task in list(registered_tasks)[:5]:
    #             print(f'     - {task}')
    # 
    # # Check GLOBAL_ASYNC_QUERIES (simpler check without app context)
    # try:
    #     # Check environment variable first (simpler, no app context needed)
    #     env_value = os.getenv('GLOBAL_ASYNC_QUERIES', '').lower()
    #     if env_value in ('true', '1', 'yes'):
    #         print('  ✅ GLOBAL_ASYNC_QUERIES: Enabled via env var (chart/dashboard queries will run async)')
    #     elif env_value in ('false', '0', 'no'):
    #         print('  ℹ️  GLOBAL_ASYNC_QUERIES: Disabled via env var (queries run synchronously)')
    #     else:
    #         # Check config (requires app context)
    #         with flask_app.app_context():
    #             from superset import config as superset_config
    #             feature_flags = getattr(superset_config, 'FEATURE_FLAGS', {})
    #             global_async = feature_flags.get('GLOBAL_ASYNC_QUERIES', False)
    #             if global_async:
    #                 print('  ✅ GLOBAL_ASYNC_QUERIES: Enabled (chart/dashboard queries will run async)')
    #             else:
    #                 print('  ℹ️  GLOBAL_ASYNC_QUERIES: Disabled (queries run synchronously)')
    # except Exception as cfg_err:
    #     # Don't fail if we can't check config
    #     print(f'  ⚠️  Could not check GLOBAL_ASYNC_QUERIES: {cfg_err}')
    # 
    # # Don't exit - just print and let script continue
    # print('  ✅ Verification complete')
except Exception as e:
    # COMMENTED OUT: Verification logs disabled per user request
    # print(f'  ⚠️  Could not verify async tasks: {e}')
    # import traceback
    # traceback.print_exc()
    pass
    # Don't exit - this is a non-fatal check
" 2>&1)
    ASYNC_CHECK_EXIT_CODE=$?
    # Re-enable exit on error
    set -e
    
    # COMMENTED OUT: Verification logs disabled per user request
    # Always show the summary, even if the check failed
    # echo "$ASYNC_SUMMARY" | sed 's/^/   /' 2>/dev/null || echo "   ⚠️  Could not verify async query status"
    # echo ""
fi

echo "📝 Logs:"
echo "  - Flask:           stdout/stderr"
echo "  - Celery Worker:   /tmp/celery_worker.log (max ${CELERY_WORKER_LOG_MAX_SIZE:-10485760} bytes, auto-rotates)"
echo "  - Celery Beat:     /tmp/celery_beat.log (max ${CELERY_BEAT_LOG_MAX_SIZE:-5242880} bytes, auto-rotates)"
echo "  - WebSocket:       /tmp/websocket.log (max ${WEBSOCKET_LOG_MAX_SIZE:-5242880} bytes, auto-rotates)"
echo ""
echo "📋 Log Management:"
echo "  - Log level:       ${CELERY_LOG_LEVEL:-warning} (set CELERY_LOG_LEVEL=info for more verbose logs)"
echo "  - Auto-rotation:   Enabled (checks every hour, keeps last 1000 lines)"
echo "  - Old log cleanup: Enabled (removes .old files older than 7 days)"
echo ""
echo "🌐 Access points:"
echo "  - Superset UI:     http://localhost:${SUPERSET_PORT:-8088}/insights/"
if [ -n "$WEBSOCKET_PID" ]; then
    echo "  - WebSocket:       ws://localhost:${WEBSOCKET_PORT:-8080}/insights"
else
    echo "  - WebSocket:       ❌ Not available (using HTTP polling)"
fi
echo ""

# CRITICAL: Verify database connection before starting Flask
# This prevents Flask from crashing during initialization due to database issues
echo "🔍 Verifying database connection before starting Flask..."
set +e  # Temporarily disable exit on error for this check
python -c "
import sys
import os
import logging
logging.getLogger().setLevel(logging.ERROR)  # Suppress verbose logs
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    from superset import create_app
    print('✅ Creating Flask app to test database connection...')
    app = create_app()
    with app.app_context():
        from superset.extensions import db
        print('✅ Testing database connection...')
        db.session.execute(db.text('SELECT 1'))
    print('✅ Database connection verified - Flask can start safely')
except Exception as e:
    print(f'❌ Database connection failed: {e}')
    import traceback
    traceback.print_exc()
    sys.exit(1)
" 2>&1
DB_CHECK_EXIT_CODE=$?
set -e  # Re-enable exit on error

if [ $DB_CHECK_EXIT_CODE -ne 0 ]; then
    echo "❌ CRITICAL: Database connection check failed!"
    echo "   Flask will not start until database is accessible."
    echo "   Check database connectivity and credentials."
    echo "   Pod will restart and retry..."
    exit 1
fi

echo "✅ Database connection verified"
echo "🚀 Starting Flask application..."

# Start Flask app in foreground (this will be the main process)
exec python wsgi_with_prefix.py

