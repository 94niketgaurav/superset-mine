#!/bin/bash
# Script to check Redis configuration and Lua script support
# Usage: Run this from within your Superset pod or any pod that can access Redis

REDIS_HOST=${REDIS_HOST:-cache.insights.svc.cluster.local}
REDIS_PORT=${REDIS_PORT:-6379}
REDIS_PASSWORD=${REDIS_PASSWORD:-""}

echo "=========================================="
echo "Redis Configuration Check"
echo "=========================================="
echo "Redis Host: $REDIS_HOST"
echo "Redis Port: $REDIS_PORT"
echo ""

# Check if redis-cli is available
if ! command -v redis-cli &> /dev/null; then
    echo "❌ redis-cli not found. Installing..."
    apk add --no-cache redis 2>/dev/null || \
    apt-get update && apt-get install -y redis-tools 2>/dev/null || \
    echo "⚠️  Please install redis-cli manually"
    exit 1
fi

# Build redis-cli command
REDIS_CMD="redis-cli -h $REDIS_HOST -p $REDIS_PORT"
if [ -n "$REDIS_PASSWORD" ]; then
    REDIS_CMD="$REDIS_CMD -a $REDIS_PASSWORD"
fi

echo "1. Testing Redis connection..."
if $REDIS_CMD ping > /dev/null 2>&1; then
    echo "✅ Redis is accessible"
    VERSION=$($REDIS_CMD INFO server 2>/dev/null | grep "redis_version" | cut -d: -f2 | tr -d '\r')
    echo "   Redis Version: $VERSION"
else
    echo "❌ Cannot connect to Redis"
    exit 1
fi

echo ""
echo "2. Testing Lua script support..."
# Test EVAL command
EVAL_RESULT=$($REDIS_CMD EVAL "return 1" 0 2>&1)
if echo "$EVAL_RESULT" | grep -q "^1$"; then
    echo "✅ EVAL command works (Lua scripts are enabled)"
elif echo "$EVAL_RESULT" | grep -q "NOSCRIPT\|command not found"; then
    echo "❌ ERROR: Lua scripts are DISABLED or not supported"
    echo "   Error: $EVAL_RESULT"
else
    echo "⚠️  Unexpected response: $EVAL_RESULT"
fi

echo ""
echo "3. Testing EVALSHA (used by Celery)..."
# First, load a script
SCRIPT_SHA=$($REDIS_CMD SCRIPT LOAD "return 1" 2>&1)
if echo "$SCRIPT_SHA" | grep -q "^[a-f0-9]\{40\}$"; then
    echo "✅ SCRIPT LOAD works (SHA: $SCRIPT_SHA)"
    # Now test EVALSHA
    EVALSHA_RESULT=$($REDIS_CMD EVALSHA "$SCRIPT_SHA" 0 2>&1)
    if echo "$EVALSHA_RESULT" | grep -q "^1$"; then
        echo "✅ EVALSHA command works (required by Celery)"
    else
        echo "❌ ERROR: EVALSHA failed"
        echo "   Error: $EVALSHA_RESULT"
    fi
else
    echo "❌ ERROR: SCRIPT LOAD failed"
    echo "   Error: $SCRIPT_SHA"
fi

echo ""
echo "4. Checking Redis configuration..."
# Try to get config (if CONFIG command is allowed)
CONFIG_CHECK=$($REDIS_CMD CONFIG GET "*" 2>&1 | head -20)
if echo "$CONFIG_CHECK" | grep -q "lua"; then
    echo "✅ Found Lua-related configuration:"
    echo "$CONFIG_CHECK" | grep -i lua
else
    echo "⚠️  Cannot access Redis CONFIG (may require authentication)"
    echo "   Or Lua config not found in output"
fi

echo ""
echo "5. Getting Redis INFO..."
echo "   Memory usage and other stats:"
$REDIS_CMD INFO memory 2>/dev/null | head -5

echo ""
echo "=========================================="
echo "Summary:"
echo "=========================================="
if $REDIS_CMD EVAL "return 1" 0 2>&1 | grep -q "^1$"; then
    echo "✅ Redis supports Lua scripts - Celery should work"
else
    echo "❌ Redis does NOT support Lua scripts - Celery will fail"
    echo ""
    echo "To fix this, you need to:"
    echo "1. Find your Redis deployment:"
    echo "   kubectl get pods -n insights | grep cache"
    echo ""
    echo "2. Access Redis config:"
    echo "   kubectl exec -it <redis-pod> -n insights -- redis-cli CONFIG GET '*'"
    echo ""
    echo "3. Check if Lua is disabled:"
    echo "   Look for 'lua-time-limit' or similar settings"
    echo ""
    echo "4. If using a ConfigMap for Redis config, check:"
    echo "   kubectl get configmap -n insights | grep redis"
    echo "   kubectl describe configmap <redis-configmap> -n insights"
fi

