#!/bin/bash
# Quick diagnostic script to check why Celery Worker and WebSocket Server might be stopped

echo "🔍 Diagnosing Celery Worker and WebSocket Server issues..."
echo ""

# Check Celery Worker
echo "📋 Celery Worker Status:"
echo "  Environment: CELERY_USER_ID=${CELERY_USER_ID:-not set}"
if pgrep -f "celery.*worker" > /dev/null; then
    WORKER_PID=$(pgrep -f "celery.*worker" | head -1)
    echo "  ✅ Process found (PID: $WORKER_PID)"
    ps -p $WORKER_PID -o pid,user,cmd
    echo "  Running as user: $(ps -p $WORKER_PID -o user= 2>/dev/null || echo 'unknown')"
else
    echo "  ❌ No Celery worker process found"
fi

if [ -f /tmp/celery_worker.log ]; then
    echo ""
    echo "  Last 30 lines of celery_worker.log:"
    tail -30 /tmp/celery_worker.log | sed 's/^/    /'
else
    echo "  ⚠️  Log file /tmp/celery_worker.log not found"
fi

echo ""
echo "📋 Celery Beat Status:"
if pgrep -f "celery.*beat" > /dev/null; then
    BEAT_PID=$(pgrep -f "celery.*beat" | head -1)
    echo "  ✅ Process found (PID: $BEAT_PID)"
    ps -p $BEAT_PID -o pid,user,cmd
else
    echo "  ❌ No Celery Beat process found"
fi

if [ -f /tmp/celery_beat.log ]; then
    echo ""
    echo "  Last 30 lines of celery_beat.log:"
    tail -30 /tmp/celery_beat.log | sed 's/^/    /'
else
    echo "  ⚠️  Log file /tmp/celery_beat.log not found"
fi

echo ""
echo "📋 WebSocket Server Status:"
if pgrep -f "node.*dist/index.js" > /dev/null || pgrep -f "superset-websocket" > /dev/null; then
    WS_PID=$(pgrep -f "node.*dist/index.js" | head -1 || pgrep -f "superset-websocket" | head -1)
    echo "  ✅ Process found (PID: $WS_PID)"
    ps -p $WS_PID -o pid,user,cmd
else
    echo "  ❌ No WebSocket server process found"
fi

if [ -f /tmp/websocket.log ]; then
    echo ""
    echo "  Last 30 lines of websocket.log:"
    tail -30 /tmp/websocket.log | sed 's/^/    /'
else
    echo "  ⚠️  Log file /tmp/websocket.log not found"
fi

# Check Redis connectivity
echo ""
echo "📋 Redis Connectivity:"
python -c "
import redis
import os
try:
    r = redis.Redis(
        host=os.getenv('REDIS_HOST', 'localhost'),
        port=int(os.getenv('REDIS_PORT', '6379')),
        password=os.getenv('REDIS_PASSWORD', '') or None,
        socket_connect_timeout=5
    )
    r.ping()
    print('  ✅ Redis is accessible')
    try:
        result = r.eval('return 1', 0)
        if result == 1:
            print('  ✅ Redis supports Lua scripts (required for Celery)')
        else:
            print('  ⚠️  Redis Lua script test returned unexpected result')
    except Exception as e:
        print(f'  ❌ Redis Lua script test failed: {e}')
        print('     This will cause NOSCRIPT errors in Celery')
except Exception as e:
    print(f'  ❌ Cannot connect to Redis: {e}')
" 2>&1 | sed 's/^/    /'

# Check WebSocket directory and build
echo ""
echo "📋 WebSocket Server Build Status:"
if [ -d "/app/superset-websocket" ]; then
    echo "  ✅ Directory exists: /app/superset-websocket"
    if [ -f "/app/superset-websocket/dist/index.js" ]; then
        echo "  ✅ Build file exists: dist/index.js"
        echo "  Build size: $(stat -c%s /app/superset-websocket/dist/index.js 2>/dev/null || stat -f%z /app/superset-websocket/dist/index.js 2>/dev/null || echo 'unknown') bytes"
    else
        echo "  ❌ Build file missing: dist/index.js"
    fi
    if [ -d "/app/superset-websocket/node_modules" ]; then
        echo "  ✅ node_modules exists"
    else
        echo "  ❌ node_modules missing - dependencies not installed"
    fi
    if [ -f "/app/superset-websocket/config.json" ]; then
        echo "  ✅ config.json exists"
    else
        echo "  ⚠️  config.json missing - will be created on startup"
    fi
else
    echo "  ❌ Directory missing: /app/superset-websocket"
fi

# Check Node.js
echo ""
echo "📋 Node.js Status:"
if command -v node &> /dev/null; then
    echo "  ✅ Node.js found: $(node --version)"
    echo "  Path: $(which node)"
else
    echo "  ❌ Node.js not found in PATH"
fi

if command -v npm &> /dev/null; then
    echo "  ✅ npm found: $(npm --version)"
else
    echo "  ❌ npm not found in PATH"
fi

echo ""
echo "💡 Common Issues:"
echo "  1. Celery Worker stopped:"
echo "     - Check Redis connection and Lua script support"
echo "     - Look for NOSCRIPT errors in celery_worker.log"
echo "     - Verify Redis is running and accessible"
echo ""
echo "  2. WebSocket Server stopped:"
echo "     - Check if dist/index.js exists and is valid"
echo "     - Verify Node.js is installed (v20.x required)"
echo "     - Check websocket.log for build or runtime errors"
echo ""
echo "  3. To restart services:"
echo "     - Restart the pod/container, OR"
echo "     - Manually start: cd /app && ./init-and-run-combined.sh"

