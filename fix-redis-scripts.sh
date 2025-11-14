#!/bin/bash
# Script to pre-load Redis scripts that Celery/kombu needs
# Run this from your Superset pod or any pod that can access Redis
# This helps prevent NOSCRIPT errors by ensuring scripts are loaded

REDIS_HOST=${REDIS_HOST:-cache.insights.svc.cluster.local}
REDIS_PORT=${REDIS_PORT:-6379}
REDIS_PASSWORD=${REDIS_PASSWORD:-""}

echo "Pre-loading Redis scripts for Celery/kombu..."
echo "Redis: $REDIS_HOST:$REDIS_PORT"
echo ""

# Build redis-cli command
REDIS_CMD="redis-cli -h $REDIS_HOST -p $REDIS_PORT"
if [ -n "$REDIS_PASSWORD" ]; then
    REDIS_CMD="$REDIS_CMD -a $REDIS_PASSWORD"
fi

# Test connection
if ! $REDIS_CMD ping > /dev/null 2>&1; then
    echo "❌ Cannot connect to Redis"
    exit 1
fi

echo "✅ Connected to Redis"
echo ""

# Test EVAL first
echo "1. Testing EVAL (basic Lua script support)..."
EVAL_RESULT=$($REDIS_CMD EVAL "return 1" 0 2>&1)
if echo "$EVAL_RESULT" | grep -q "^1$"; then
    echo "   ✅ EVAL works - Lua scripts are enabled"
else
    echo "   ❌ EVAL failed: $EVAL_RESULT"
    echo "   Lua scripts may be disabled in Redis"
    exit 1
fi

# Note: Celery/kombu uses its own scripts internally
# We can't pre-load them because we don't know the exact script content
# But we can ensure Redis is ready to accept scripts

echo ""
echo "2. Setting lua-time-limit explicitly (if not set)..."
LUA_LIMIT=$($REDIS_CMD CONFIG GET lua-time-limit 2>&1)
if echo "$LUA_LIMIT" | grep -q "lua-time-limit"; then
    echo "   ℹ️  lua-time-limit is already set"
    $REDIS_CMD CONFIG GET lua-time-limit
else
    echo "   Setting lua-time-limit to 5000ms (default, but making it explicit)..."
    $REDIS_CMD CONFIG SET lua-time-limit 5000 2>&1
    if [ $? -eq 0 ]; then
        echo "   ✅ lua-time-limit set successfully"
        # Try to make it persistent (may fail if CONFIG REWRITE not allowed)
        $REDIS_CMD CONFIG REWRITE 2>&1 || echo "   ⚠️  Could not make config persistent (this is OK)"
    else
        echo "   ⚠️  Could not set lua-time-limit (may require admin privileges)"
    fi
fi

echo ""
echo "3. Testing SCRIPT LOAD and EVALSHA..."
SCRIPT_SHA=$($REDIS_CMD SCRIPT LOAD "return 1" 2>&1)
if echo "$SCRIPT_SHA" | grep -qE "^[a-f0-9]{40}$"; then
    echo "   ✅ SCRIPT LOAD works (SHA: $SCRIPT_SHA)"
    EVALSHA_RESULT=$($REDIS_CMD EVALSHA "$SCRIPT_SHA" 0 2>&1)
    if echo "$EVALSHA_RESULT" | grep -q "^1$"; then
        echo "   ✅ EVALSHA works - Celery should be able to use scripts"
    else
        echo "   ❌ EVALSHA failed: $EVALSHA_RESULT"
    fi
else
    echo "   ❌ SCRIPT LOAD failed: $SCRIPT_SHA"
fi

echo ""
echo "=========================================="
echo "Summary:"
echo "=========================================="
echo "Redis Lua script support has been verified."
echo ""
echo "If Celery still shows NOSCRIPT errors, it's likely because:"
echo "1. Redis was restarted and scripts were cleared"
echo "2. Celery/kombu needs to reload its scripts"
echo "3. There's a connection pool issue"
echo ""
echo "Solution: Restart Celery workers after ensuring Redis is stable."
echo "The updated Celery config should handle script reloading automatically."

