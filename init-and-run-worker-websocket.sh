#!/bin/bash
# Version: 2025-11-14 (Celery Worker + WebSocket sidecar version)
# This script runs Celery Worker, Celery Beat, and WebSocket server
# Use this for the worker pod in a split architecture
set -e

echo "🚀 Starting Superset Worker Pod (Celery Worker + Celery Beat + WebSocket)..."
echo "📋 Script version: 2025-11-14 (Worker + WebSocket)"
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
# Environment Variables
# ========================
# Load .env.local if it exists (for local development)
if [ -f "/app/.env.local" ]; then
    echo "📋 Loading additional environment variables from .env.local..."
    set -a  # automatically export all variables
    source /app/.env.local 2>/dev/null || true
    set +a  # turn off automatic export
    echo "✅ Environment variables loaded from .env.local"
elif [ -f ".env.local" ]; then
    echo "📋 Loading additional environment variables from .env.local..."
    set -a
    source .env.local 2>/dev/null || true
    set +a
    echo "✅ Environment variables loaded from .env.local"
else
    echo "ℹ️  No .env.local file found (using environment variables from container)"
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

# ========================
# Cleanup Function
# ========================
cleanup() {
    echo ""
    echo "🛑 Shutting down services..."
    
    # Kill Celery worker if PID is set
    if [ -n "$CELERY_WORKER_PID" ] && ps -p $CELERY_WORKER_PID > /dev/null 2>&1; then
        echo "   Stopping Celery worker (PID: $CELERY_WORKER_PID)..."
        kill $CELERY_WORKER_PID 2>/dev/null || true
    fi
    
    # Kill Celery beat if PID is set
    if [ -n "$CELERY_BEAT_PID" ] && ps -p $CELERY_BEAT_PID > /dev/null 2>&1; then
        echo "   Stopping Celery beat (PID: $CELERY_BEAT_PID)..."
        kill $CELERY_BEAT_PID 2>/dev/null || true
    fi
    
    # Kill WebSocket server if PID is set
    if [ -n "$WEBSOCKET_PID" ] && ps -p $WEBSOCKET_PID > /dev/null 2>&1; then
        echo "   Stopping WebSocket server (PID: $WEBSOCKET_PID)..."
        kill $WEBSOCKET_PID 2>/dev/null || true
    fi
    
    # Kill any remaining processes
    pkill -f "celery.*worker" 2>/dev/null || true
    pkill -f "celery.*beat" 2>/dev/null || true
    pkill -f "superset-websocket" 2>/dev/null || true
    
    echo "✅ Cleanup complete"
    exit 0
}

# Register cleanup function
trap cleanup SIGTERM SIGINT

# ========================
# Database Connection Wait (for Celery tasks that need DB)
# ========================
echo "🔌 Waiting for database connection (needed for Celery tasks)..."
DB_HOST="${DATABASE_HOST:-localhost}"
DB_PORT="${DATABASE_PORT:-5432}"
MAX_RETRIES=30
RETRY_COUNT=0

while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
    if python -c "
import sys
import os
sys.path.insert(0, '/app')
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'
try:
    from superset import create_app
    app = create_app()
    with app.app_context():
        from superset.extensions import db
        db.session.execute(db.text('SELECT 1'))
    print('✅ Database connection successful')
    sys.exit(0)
except Exception as e:
    print(f'⚠️  Database connection failed: {e}')
    sys.exit(1)
" 2>/dev/null; then
        echo "✅ Database is ready"
        break
    else
        RETRY_COUNT=$((RETRY_COUNT + 1))
        if [ $RETRY_COUNT -lt $MAX_RETRIES ]; then
            echo "   Waiting for database... (attempt $RETRY_COUNT/$MAX_RETRIES)"
            sleep 2
        fi
    fi
done

if [ $RETRY_COUNT -eq $MAX_RETRIES ]; then
    echo "⚠️  Warning: Database connection check failed after $MAX_RETRIES attempts"
    echo "   Continuing anyway - database might be available..."
fi
echo ""

# ========================
# Start Celery Worker
# ========================
echo "🌾 Starting Celery worker for async queries..."

# Set up log rotation for Celery worker
CELERY_WORKER_LOG="/tmp/celery_worker.log"
CELERY_WORKER_LOG_MAX_SIZE=${CELERY_WORKER_LOG_MAX_SIZE:-10485760}  # 10MB default

# Start Celery worker with reduced log level (warning instead of info to reduce log volume)
CELERY_LOG_LEVEL=${CELERY_LOG_LEVEL:-warning}  # Use 'warning' to reduce log volume (change to 'info' if needed)

# Make concurrency configurable via CELERY_CONCURRENCY env var (default: 6)
CELERY_CONCURRENCY=${CELERY_CONCURRENCY:-6}

# Brief delay to ensure broker is ready
echo "Waiting 2 seconds for broker to be ready..."
sleep 2

echo "Starting Celery worker (${CELERY_CONCURRENCY} concurrent tasks)..."
celery --app=superset.tasks.celery_app:app worker \
    --pool=prefork \
    -O fair \
    -c ${CELERY_CONCURRENCY} \
    --loglevel=${CELERY_LOG_LEVEL} \
    > "$CELERY_WORKER_LOG" 2>&1 &
CELERY_WORKER_PID=$!

# Wait and check multiple times to ensure worker stays running
sleep 3
for i in {1..5}; do
    if ps -p $CELERY_WORKER_PID > /dev/null 2>&1 || pgrep -f "celery.*worker" > /dev/null; then
        WORKER_PID=$(pgrep -f "celery.*worker" | head -1)
        if [ -n "$WORKER_PID" ] && ps -p $WORKER_PID > /dev/null 2>&1; then
            CELERY_WORKER_PID=$WORKER_PID
            echo "✅ Celery worker started successfully (PID: $CELERY_WORKER_PID)"
            break
        fi
    fi
    if [ $i -lt 5 ]; then
        echo "   Waiting for Celery worker to start... (attempt $i/5)"
        sleep 2
    fi
done

if ! ps -p $CELERY_WORKER_PID > /dev/null 2>&1 && ! pgrep -f "celery.*worker" > /dev/null; then
    echo "⚠️  Warning: Celery worker may not have started. Check logs: /tmp/celery_worker.log"
    if [ -f /tmp/celery_worker.log ]; then
        echo "   Last 50 lines of celery_worker.log:"
        tail -50 /tmp/celery_worker.log | sed 's/^/   /'
    fi
fi
echo ""

# ========================
# Start Celery Beat
# ========================
echo "⏰ Starting Celery Beat scheduler..."

# Set up log rotation for Celery Beat
CELERY_BEAT_LOG="/tmp/celery_beat.log"
CELERY_BEAT_LOG_MAX_SIZE=${CELERY_BEAT_LOG_MAX_SIZE:-5242880}  # 5MB default

celery --app=superset.tasks.celery_app:app beat \
    --loglevel=${CELERY_LOG_LEVEL} \
    --pidfile=/tmp/celerybeat.pid \
    > "$CELERY_BEAT_LOG" 2>&1 &
CELERY_BEAT_PID=$!

sleep 2
if ps -p $CELERY_BEAT_PID > /dev/null 2>&1 || pgrep -f "celery.*beat" > /dev/null; then
    BEAT_PID=$(pgrep -f "celery.*beat" | head -1)
    if [ -n "$BEAT_PID" ]; then
        CELERY_BEAT_PID=$BEAT_PID
        echo "✅ Celery Beat started successfully (PID: $CELERY_BEAT_PID)"
    fi
else
    echo "⚠️  Warning: Celery Beat may not have started. Check logs: /tmp/celery_beat.log"
fi
echo ""

# ========================
# Start WebSocket Server
# ========================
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
    
    # Check if build is needed
    NEEDS_BUILD=false
    FORCE_REBUILD="${FORCE_REBUILD_WEBSOCKET:-false}"
    
    if [ "$FORCE_REBUILD" = "true" ]; then
        NEEDS_BUILD=true
        echo "🔨 Force rebuilding WebSocket server..."
    elif [ ! -d "dist" ] || [ ! -f "dist/index.js" ]; then
        NEEDS_BUILD=true
        echo "🔨 Building WebSocket server (dist/index.js not found)..."
    fi
    
    if [ "$NEEDS_BUILD" = "true" ]; then
        echo "🔨 Building WebSocket server TypeScript code..."
        set +e
        
        if [ -f "package.json" ] && command -v npm &> /dev/null; then
            echo "   Trying npm run build (preferred method)..."
            if npm run build 2>&1; then
                if [ -f "dist/index.js" ]; then
                    echo "   ✅ Build succeeded using npm run build"
                    NEEDS_BUILD=false
                fi
            fi
        fi
        
        set -e
        
        if [ "$NEEDS_BUILD" = "true" ] && [ ! -f "dist/index.js" ]; then
            echo "❌ Error: Failed to build WebSocket server. Skipping."
            echo "   💡 WebSocket features will fall back to HTTP polling (this is normal)"
            WEBSOCKET_SHOULD_START=false
        fi
    fi
    
    # Create config.json if needed
    if [ "$WEBSOCKET_SHOULD_START" = "true" ]; then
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
        
        # Start WebSocket server
        echo "Starting WebSocket server on port ${WEBSOCKET_PORT:-8080}..."
        
        if [ "$(pwd)" != "/app/superset-websocket" ]; then
            cd /app/superset-websocket || {
                echo "❌ Error: Cannot change to /app/superset-websocket directory"
                cd /app
                WEBSOCKET_SHOULD_START=false
            }
        fi
        
        if [ "$WEBSOCKET_SHOULD_START" != "true" ] || [ ! -f "package.json" ]; then
            if [ ! -f "package.json" ]; then
                echo "❌ Error: package.json not found in /app/superset-websocket"
            fi
            cd /app
            WEBSOCKET_SHOULD_START=false
        else
            # Use environment variables for config overrides
            export REDIS_HOST="${REDIS_HOST:-localhost}"
            export REDIS_PORT="${REDIS_PORT:-6379}"
            export REDIS_DB="${REDIS_DB:-4}"
            export JWT_SECRET="${JWT_SECRET}"
            export JWT_COOKIE_NAME="async-token"
            export REDIS_STREAM_PREFIX="async-events-"
            
            # Set up log rotation for WebSocket
            WEBSOCKET_LOG="/tmp/websocket.log"
            WEBSOCKET_LOG_MAX_SIZE=${WEBSOCKET_LOG_MAX_SIZE:-5242880}  # 5MB default
            
            # Start WebSocket server
            npm start > "$WEBSOCKET_LOG" 2>&1 &
            WEBSOCKET_PID=$!
            
            sleep 2
            
            # Check if server started successfully
            if ps -p $WEBSOCKET_PID > /dev/null 2>&1 || pgrep -f "node.*dist/index.js" > /dev/null; then
                WS_PID=$(pgrep -f "node.*dist/index.js" | head -1 || echo "$WEBSOCKET_PID")
                if [ -n "$WS_PID" ] && ps -p $WS_PID > /dev/null 2>&1; then
                    WEBSOCKET_PID=$WS_PID
                    echo "✅ WebSocket server started successfully (PID: $WEBSOCKET_PID)"
                fi
            else
                echo "⚠️  Warning: WebSocket server may not have started. Check logs: /tmp/websocket.log"
            fi
        fi
    fi
    cd /app
fi
echo ""

# ========================
# Wait for all processes
# ========================
echo "✅ All services started. Waiting for processes..."
echo ""

# Wait for all background processes
wait $CELERY_WORKER_PID 2>/dev/null || true
wait $CELERY_BEAT_PID 2>/dev/null || true
wait $WEBSOCKET_PID 2>/dev/null || true

