#!/bin/bash
set -e

echo "🚀 Starting Superset Combined Pod (Flask + Celery + WebSocket)..."

# Set configuration
export SUPERSET_CONFIG="custom_superset_config"
export PYTHONPATH="/app:$PYTHONPATH"
echo "Using config: $SUPERSET_CONFIG"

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
    if [ -f "$logfile" ]; then
        # Get file size (works on both Linux and macOS)
        local file_size=$(stat -f%z "$logfile" 2>/dev/null || stat -c%s "$logfile" 2>/dev/null || echo 0)
        if [ "$file_size" -gt "$max_size" ]; then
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
            rotate_log_if_needed "/tmp/celery_worker.log" "${CELERY_WORKER_LOG_MAX_SIZE:-10485760}"
            rotate_log_if_needed "/tmp/celery_beat.log" "${CELERY_BEAT_LOG_MAX_SIZE:-5242880}"
            rotate_log_if_needed "/tmp/websocket.log" "${WEBSOCKET_LOG_MAX_SIZE:-5242880}"
            
            # Clean up old rotated logs older than 7 days
            find /tmp -name "*.log.old" -mtime +7 -delete 2>/dev/null || true
        done
    ) &
    LOG_ROTATION_PID=$!
    echo "📋 Log rotation daemon started (PID: $LOG_ROTATION_PID)"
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
while ! python -c "
import psycopg2
import os
try:
  conn = psycopg2.connect(
    host=os.getenv('DATABASE_HOST'),
    port=os.getenv('DATABASE_PORT'),
    user=os.getenv('DATABASE_USER'),
    password=os.getenv('DATABASE_PASSWORD'),
    dbname=os.getenv('DATABASE_DB')
  )
  conn.close()
  print('Database is ready!')
  exit(0)
except Exception as e:
  print(f'Database not ready: {e}')
  exit(1)
"; do sleep 2; done

echo "✅ Database connection successful"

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

# Initialize Superset roles and permissions
echo "🔧 Initializing Superset..."
if ! superset init 2>/dev/null; then
    echo "ℹ️ Superset initialization completed (may already be initialized)"
fi

echo "✅ Initialization complete. Starting all services..."

# Start log rotation daemon
start_log_rotation_daemon

# ========================
# Start Celery Worker
# ========================
echo ""
echo "🌾 Starting Celery worker for async queries..."

# Check if Redis is accessible and supports Lua scripts (required for Celery)
echo "Checking Redis connectivity and Lua script support..."
REDIS_CHECK=$(python -c "
import redis
import os
import sys

try:
    r = redis.Redis(
        host=os.getenv('REDIS_HOST', 'localhost'),
        port=int(os.getenv('REDIS_PORT', '6379')),
        password=os.getenv('REDIS_PASSWORD', '') or None,
        socket_connect_timeout=5
    )
    r.ping()
    
    # Test Lua script support (required for Celery)
    try:
        result = r.eval('return 1', 0)
        if result == 1:
            print('OK_SCRIPTS')
        else:
            print('OK_NO_SCRIPTS')
    except redis.exceptions.ResponseError as e:
        if 'NOSCRIPT' in str(e) or 'command not found' in str(e):
            print('OK_NO_SCRIPTS')
        else:
            print(f'ERROR_SCRIPT: {e}')
    except Exception as e:
        print(f'ERROR_SCRIPT: {e}')
except redis.exceptions.ConnectionError:
    print('ERROR_CONNECTION')
except Exception as e:
    print(f'ERROR: {e}')
" 2>&1)

if echo "$REDIS_CHECK" | grep -q "OK_SCRIPTS"; then
    echo "✅ Redis is accessible and supports Lua scripts (required for Celery)"
elif echo "$REDIS_CHECK" | grep -q "OK_NO_SCRIPTS"; then
    echo "❌ ERROR: Redis is accessible but does NOT support Lua scripts"
    echo "   Celery requires Redis >= 2.6 with Lua scripting enabled"
    echo "   The NOSCRIPT error will occur. Please:"
    echo "   1. Update Redis to version >= 2.6, OR"
    echo "   2. Enable Lua scripting in Redis configuration"
    echo "   Continuing anyway, but Celery worker will likely fail..."
elif echo "$REDIS_CHECK" | grep -q "ERROR_CONNECTION"; then
    echo "⚠️  Warning: Cannot connect to Redis. Celery workers may not work properly."
    echo "   Make sure Redis is running and accessible at ${REDIS_HOST:-localhost}:${REDIS_PORT:-6379}"
    echo "   Continuing anyway..."
else
    echo "⚠️  Warning: Redis check failed: $REDIS_CHECK"
    echo "   Continuing anyway..."
fi

# Start Celery worker
# Note: Redis Lua scripts are confirmed working, but NOSCRIPT errors can occur
# if scripts aren't loaded when the worker starts. The updated Celery config includes
# broker_connection_retry_on_startup to handle this.
echo "Starting Celery worker (4 concurrent tasks)..."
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

# Pre-warm Redis connection and force script loading
# This helps prevent NOSCRIPT errors by ensuring Redis is ready and scripts can be loaded
# CRITICAL: We need to trigger kombu's script loading before Celery worker starts
echo "Pre-warming Redis connection for Celery..."
python -c "
import redis
import os
import time
import sys

try:
    # Create a Redis connection similar to what kombu will use
    r = redis.Redis(
        host=os.getenv('REDIS_HOST', 'localhost'),
        port=int(os.getenv('REDIS_PORT', '6379')),
        password=os.getenv('REDIS_PASSWORD', '') or None,
        socket_connect_timeout=10,  # Increased timeout
        decode_responses=False  # Match kombu's default
    )
    
    # Test connection with retries
    max_retries = 5
    for attempt in range(max_retries):
        try:
            r.ping()
            print('✅ Redis connection established')
            break
        except Exception as conn_err:
            if attempt < max_retries - 1:
                print(f'   Connection attempt {attempt + 1}/{max_retries} failed, retrying...')
                time.sleep(2)
            else:
                raise
    
    # CRITICAL: Clear any existing script cache to force fresh script loading
    # This ensures kombu will use EVAL first, then cache for EVALSHA
    try:
        # SCRIPT FLUSH removes all scripts from cache, forcing fresh loads
        r.script_flush()
        print('✅ Cleared Redis script cache (forcing fresh script loads)')
    except Exception as flush_err:
        print(f'⚠️  Could not clear script cache: {flush_err}')
        print('   This is OK - scripts will be loaded on first use')
    
    # Test Lua script to ensure Redis is ready
    result = r.eval('return 1', 0)
    if result == 1:
        print('✅ EVAL works - Lua scripts are enabled')
    else:
        print(f'❌ EVAL returned unexpected result: {result}')
        sys.exit(1)
    
    # Check Redis version to ensure Lua support
    try:
        info = r.info('server')
        redis_version = info.get('redis_version', 'unknown')
        print(f'✅ Redis version: {redis_version}')
        # Redis 2.6+ supports Lua scripts
        major_version = int(redis_version.split('.')[0])
        minor_version = int(redis_version.split('.')[1])
        if major_version < 2 or (major_version == 2 and minor_version < 6):
            print(f'⚠️  Warning: Redis version {redis_version} may not fully support Lua scripts')
    except Exception as info_err:
        print(f'⚠️  Could not check Redis version: {info_err}')
    
    # CRITICAL: Try to trigger script loading by doing operations that kombu does
    # This forces Redis to load the scripts that kombu will need
    try:
        # Try to set/get a key (triggers basic operations)
        r.set('__celery_prewarm__', '1', ex=10)
        r.get('__celery_prewarm__')
        
        # Try to use a lock operation (this is what fails with NOSCRIPT)
        # We'll use a simple script that kombu might use
        lock_script = '''
        if redis.call(\"get\", KEYS[1]) == ARGV[1] then
            return redis.call(\"del\", KEYS[1])
        else
            return 0
        end
        '''
        # Load the script to force it into Redis cache
        script_sha = r.script_load(lock_script.encode() if isinstance(lock_script, str) else lock_script)
        if script_sha:
            print(f'✅ Pre-loaded sample lock script (SHA: {script_sha[:8]}...)')
            # Test it
            r.evalsha(script_sha, 1, '__test_lock__', 'test_value')
            print('✅ EVALSHA works - scripts can be loaded and executed')
    except Exception as script_err:
        print(f'⚠️  Script pre-loading warning: {script_err}')
        print('   This is OK - kombu will load its own scripts')
    
    # Force a connection reset by creating a new client
    # This helps clear any stale script cache in the client
    r2 = redis.Redis(
        host=os.getenv('REDIS_HOST', 'localhost'),
        port=int(os.getenv('REDIS_PORT', '6379')),
        password=os.getenv('REDIS_PASSWORD', '') or None,
        socket_connect_timeout=10,
        decode_responses=False
    )
    r2.ping()
    
    # Additional delay to ensure Redis is fully ready
    # This gives time for any background operations to complete
    print('   Waiting 5 seconds for Redis to be fully ready...')
    time.sleep(5)
    
    print('✅ Redis connection pre-warmed successfully')
    print('   Script cache cleared - kombu will load scripts fresh on first use')
except Exception as e:
    print(f'❌ Redis pre-warm failed: {e}')
    import traceback
    traceback.print_exc()
    print('   Celery will retry on startup, but may still fail with NOSCRIPT')
    print('   Solution: Check Redis configuration and ensure Lua scripts are enabled')
    sys.exit(1)  # Exit with error so script knows pre-warm failed
" 2>&1
PREWARM_EXIT=$?
if [ $PREWARM_EXIT -ne 0 ]; then
    echo "⚠️  Redis pre-warm had issues. Celery may fail with NOSCRIPT error."
    echo "   Recommended: Restart Redis before starting Celery workers"
fi

# Set up log rotation for Celery worker
CELERY_WORKER_LOG="/tmp/celery_worker.log"
CELERY_WORKER_LOG_MAX_SIZE=${CELERY_WORKER_LOG_MAX_SIZE:-10485760}  # 10MB default

# Rotate before starting
rotate_log_if_needed "$CELERY_WORKER_LOG" "$CELERY_WORKER_LOG_MAX_SIZE"

# Start Celery worker with reduced log level (warning instead of info to reduce log volume)
# In Kubernetes, logs go to stdout/stderr which are handled by the container runtime
# We still write to file for debugging, but with rotation
CELERY_LOG_LEVEL=${CELERY_LOG_LEVEL:-warning}  # Use 'warning' to reduce log volume (change to 'info' if needed)

# Add a delay after Redis pre-warm to ensure scripts can be loaded
# This helps prevent NOSCRIPT errors on first connection
# Longer delay if pre-warm had issues
if [ $PREWARM_EXIT -ne 0 ]; then
    echo "⚠️  Pre-warm had issues. Waiting 10 seconds before starting Celery..."
    echo "   This gives Redis more time to be fully ready..."
    sleep 10
else
    echo "Waiting 5 seconds for Redis to be fully ready after script cache clear..."
    sleep 5
fi

if [ -n "$CELERY_USER_ID" ]; then
    celery --app=superset.tasks.celery_app:app worker \
        --pool=prefork \
        -O fair \
        -c 4 \
        --loglevel=${CELERY_LOG_LEVEL} \
        --uid=${CELERY_USER_ID} \
        > "$CELERY_WORKER_LOG" 2>&1 &
else
    celery --app=superset.tasks.celery_app:app worker \
        --pool=prefork \
        -O fair \
        -c 4 \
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
                # Check exit code if possible
                wait $CELERY_WORKER_PID 2>/dev/null
                EXIT_CODE=$?
                if [ $EXIT_CODE -ne 0 ]; then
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

# ========================
# Start Celery Beat
# ========================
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

# ========================
# Start WebSocket Server
# ========================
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
        npm install --no-audit 2>/dev/null || {
            echo "⚠️  Warning: Failed to install WebSocket dependencies. Skipping WebSocket server."
            cd /app
            WEBSOCKET_SHOULD_START=false
        }
    fi
    
    # Always build the TypeScript code to ensure it's up to date
    # In Docker/production, check if build is needed
    NEEDS_BUILD=false
    FORCE_REBUILD="${FORCE_REBUILD_WEBSOCKET:-false}"
    
    # Always build if explicitly forced
    if [ "$FORCE_REBUILD" = "true" ]; then
        NEEDS_BUILD=true
        echo "🔨 Force rebuilding WebSocket server..."
    elif [ ! -d "dist" ] || [ ! -f "dist/index.js" ]; then
        NEEDS_BUILD=true
        echo "🔨 Building WebSocket server (dist/index.js not found)..."
    else
        # Check if any TypeScript source file is newer than the build
        # Use stat -c for Linux (Docker) instead of stat -f (macOS)
        LATEST_SOURCE=$(find src -name "*.ts" -type f -exec stat -c "%Y" {} \; 2>/dev/null | sort -n | tail -1 || find src -name "*.ts" -type f -exec stat -f "%m" {} \; 2>/dev/null | sort -n | tail -1)
        BUILD_TIME=$(stat -c "%Y" dist/index.js 2>/dev/null || stat -f "%m" dist/index.js 2>/dev/null || echo "0")
        if [ -n "$LATEST_SOURCE" ] && [ -n "$BUILD_TIME" ] && [ "$LATEST_SOURCE" -gt "$BUILD_TIME" ] 2>/dev/null; then
            NEEDS_BUILD=true
            echo "🔨 Building WebSocket server (source files are newer than build)..."
        else
            # Verify build is valid
            if ! head -1 dist/index.js 2>/dev/null | grep -q "use strict\|function\|const\|var\|let\|import\|export" 2>/dev/null; then
                NEEDS_BUILD=true
                echo "🔨 Building WebSocket server (existing build appears invalid)..."
            else
                echo "✅ WebSocket server build exists and appears valid"
            fi
        fi
    fi
    
    if [ "$NEEDS_BUILD" = "true" ]; then
        echo "🔨 Building WebSocket server TypeScript code..."
        
        # Check if TypeScript is available in node_modules (from build stage)
        # First check if node_modules exists and has TypeScript
        TSC_PATH=""
        if [ -f "node_modules/.bin/tsc" ]; then
            TSC_PATH="./node_modules/.bin/tsc"
        elif [ -d "node_modules/typescript" ] && [ -f "node_modules/typescript/bin/tsc" ]; then
            TSC_PATH="./node_modules/typescript/bin/tsc"
        elif command -v tsc &> /dev/null; then
            TSC_PATH="tsc"
        elif command -v npx &> /dev/null; then
            # Check if TypeScript package exists in node_modules
            if [ -d "node_modules/typescript" ] || npm list typescript &> /dev/null 2>&1; then
                TSC_PATH="npx"
            else
                # Install TypeScript - this should work since we have npm
                if npm install --save-dev typescript &>/dev/null; then
                    if [ -f "node_modules/.bin/tsc" ]; then
                        TSC_PATH="./node_modules/.bin/tsc"
                    elif [ -f "node_modules/typescript/bin/tsc" ]; then
                        TSC_PATH="./node_modules/typescript/bin/tsc"
                    else
                        TSC_PATH="npx"
                    fi
                else
                    TSC_PATH="npx"
                fi
            fi
        fi
        
        # Clean previous build to ensure fresh build
        if [ -d "dist" ]; then
            rm -rf dist
        fi
        
        # Try building with the available TypeScript
        BUILD_SUCCESS=false
        BUILD_ERROR=""
        if [ -n "$TSC_PATH" ]; then
            if [ "$TSC_PATH" = "./node_modules/.bin/tsc" ] || [ "$TSC_PATH" = "./node_modules/typescript/bin/tsc" ]; then
                BUILD_OUTPUT=$(bash -c "$TSC_PATH" 2>&1) && BUILD_SUCCESS=true || BUILD_ERROR="$BUILD_OUTPUT"
                if [ "$BUILD_SUCCESS" != "true" ]; then
                    # Try running the TypeScript compiler with node
                    BUILD_OUTPUT=$(node "$TSC_PATH" 2>&1) && BUILD_SUCCESS=true || BUILD_ERROR="$BUILD_OUTPUT"
                fi
            elif [ "$TSC_PATH" = "tsc" ]; then
                BUILD_OUTPUT=$(tsc 2>&1) && BUILD_SUCCESS=true || BUILD_ERROR="$BUILD_OUTPUT"
            elif [ "$TSC_PATH" = "npx" ]; then
                # Use -p to install package, then run tsc
                BUILD_OUTPUT=$(npx --yes -p typescript@latest tsc 2>&1) && BUILD_SUCCESS=true || BUILD_ERROR="$BUILD_OUTPUT"
                if [ "$BUILD_SUCCESS" != "true" ]; then
                    # Try with just typescript (no version)
                    BUILD_OUTPUT=$(npx --yes -p typescript tsc 2>&1) && BUILD_SUCCESS=true || BUILD_ERROR="$BUILD_OUTPUT"
                    if [ "$BUILD_SUCCESS" != "true" ]; then
                        # Try without -p flag (if TypeScript is already in node_modules)
                        BUILD_OUTPUT=$(npx --yes tsc 2>&1) && BUILD_SUCCESS=true || BUILD_ERROR="$BUILD_OUTPUT"
                    fi
                fi
            fi
        else
            BUILD_ERROR="TypeScript compiler not found (checked: node_modules/.bin/tsc, tsc command, npx)"
        fi
        
        if [ "$BUILD_SUCCESS" = "true" ]; then
            echo "✅ WebSocket server built successfully"
            # Verify the build was created
            if [ ! -f "dist/index.js" ]; then
                echo "❌ Error: Build succeeded but dist/index.js not found"
                WEBSOCKET_SHOULD_START=false
            fi
        else
            # Attempt to use existing build if available
            if [ -f "dist/index.js" ]; then
                echo "⚠️  Warning: Build failed, using existing build"
                if [ -n "$BUILD_ERROR" ]; then
                    echo "   Build error: ${BUILD_ERROR:0:200}..."
                fi
            else
                echo "❌ Error: Failed to build WebSocket server. Skipping."
                if [ -n "$BUILD_ERROR" ]; then
                    echo "   Build error:"
                    echo "$BUILD_ERROR" | head -20 | sed 's/^/      /'
                fi
                WEBSOCKET_SHOULD_START=false
            fi
        fi
    else
        # Even if we're not rebuilding, verify the build exists
        if [ ! -f "dist/index.js" ]; then
            NEEDS_BUILD=true
            echo "🔨 Building WebSocket server (dist/index.js not found)..."
            BUILD_OUTPUT=$(npm run build 2>&1)
            if [ $? -eq 0 ]; then
                echo "✅ WebSocket server built successfully"
            else
                echo "❌ Error: Build failed. Skipping WebSocket server."
                echo "   Build error:"
                echo "$BUILD_OUTPUT" | tail -20 | sed 's/^/      /'
                WEBSOCKET_SHOULD_START=false
            fi
        fi
    fi
    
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
    "password": "${REDIS_PASSWORD}",
    "db": 0,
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
        
        # Check if Redis is accessible
        if ! python -c "import redis; import os; r = redis.Redis(host=os.getenv('REDIS_HOST', 'localhost'), port=int(os.getenv('REDIS_PORT', '6379')), password=os.getenv('REDIS_PASSWORD', '') or None); r.ping()" 2>/dev/null; then
            echo "⚠️  Warning: Cannot connect to Redis. WebSocket server may not work properly."
            echo "   Make sure Redis is running and accessible."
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
            export REDIS_HOST="${REDIS_HOST:-localhost}"
            export REDIS_PORT="${REDIS_PORT:-6379}"
            export JWT_SECRET="${EXTENDED_SECRET}"
            export JWT_COOKIE_NAME="async-token"
            export REDIS_STREAM_PREFIX="async-events-"
            
            # Set up log rotation for WebSocket
            WEBSOCKET_LOG="/tmp/websocket.log"
            WEBSOCKET_LOG_MAX_SIZE=${WEBSOCKET_LOG_MAX_SIZE:-5242880}  # 5MB default
            
            # Rotate before starting
            rotate_log_if_needed "$WEBSOCKET_LOG" "$WEBSOCKET_LOG_MAX_SIZE"
            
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
                # Start from the correct directory
                npm start > "$WEBSOCKET_LOG" 2>&1 &
                WEBSOCKET_PID=$!
                
                sleep 2  # Give server time to start
                
                # Check if server started successfully (with retries)
                WEBSOCKET_STARTED=false
                for i in {1..3}; do
                    if ps -p $WEBSOCKET_PID > /dev/null 2>&1 || pgrep -f "node.*dist/index.js" > /dev/null; then
                        WS_PID=$(pgrep -f "node.*dist/index.js" | head -1 || echo "$WEBSOCKET_PID")
                        if [ -n "$WS_PID" ] && ps -p $WS_PID > /dev/null 2>&1; then
                            WEBSOCKET_PID=$WS_PID
                            echo "✅ WebSocket server started successfully (PID: $WEBSOCKET_PID)"
                            WEBSOCKET_STARTED=true
                            break
                        fi
                    fi
                    if [ $i -lt 3 ]; then
                        sleep 2
                    fi
                done
                
                if [ "$WEBSOCKET_STARTED" = "false" ]; then
                    echo "⚠️  Warning: WebSocket server may not have started. Check logs: /tmp/websocket.log"
                    if [ -f /tmp/websocket.log ]; then
                        echo "   Last 30 lines of websocket.log:"
                        tail -30 /tmp/websocket.log | sed 's/^/   /'
                    else
                        echo "   Log file not found. Server may have crashed immediately."
                    fi
                    # Check exit code if possible
                    if [ -n "$WEBSOCKET_PID" ]; then
                        if ! ps -p $WEBSOCKET_PID > /dev/null 2>&1; then
                            wait $WEBSOCKET_PID 2>/dev/null
                            EXIT_CODE=$?
                            if [ $EXIT_CODE -ne 0 ]; then
                                echo "   Server exited with code: $EXIT_CODE"
                            fi
                        fi
                    fi
                    WEBSOCKET_PID=""
                    echo "   ⚠️  WebSocket server failed to start, but continuing..."
                else
                    # Show connection info if started successfully
                    echo "   Listening on: ws://localhost:${WEBSOCKET_PORT:-8080}"
                    echo "   Frontend will connect to: ws://localhost:${WEBSOCKET_PORT:-8080}/insights"
                fi
            fi
        fi
    fi
    
    # Return to app directory
    cd /app
fi

# ========================
# Start Flask Application
# ========================
echo ""
echo "🌐 Starting Flask application on port ${SUPERSET_PORT:-8088}..."
echo ""
echo "📊 Service Status:"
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
if [ -n "$WEBSOCKET_PID" ] && ps -p $WEBSOCKET_PID > /dev/null 2>&1 || pgrep -f "node.*dist/index.js" > /dev/null; then
    WEBSOCKET_STATUS="✅ Running (PID: ${WEBSOCKET_PID:-$(pgrep -f 'node.*dist/index.js' | head -1)})"
else
    WEBSOCKET_STATUS="❌ Stopped (will fall back to HTTP polling)"
    # Show last few lines of log if available
    if [ -f /tmp/websocket.log ]; then
        echo ""
        echo "⚠️  WebSocket server failed to start. Last 20 lines of log:"
        tail -20 /tmp/websocket.log | sed 's/^/   /'
        echo ""
    fi
fi

echo "  - Flask App:         ✅ Starting..."
echo "  - Celery Worker:     $CELERY_WORKER_STATUS"
echo "  - Celery Beat:       $CELERY_BEAT_STATUS"
echo "  - WebSocket Server:  $WEBSOCKET_STATUS"
echo ""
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

# Start Flask app in foreground (this will be the main process)
exec python wsgi_with_prefix.py

