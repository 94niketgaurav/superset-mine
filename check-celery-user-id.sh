#!/bin/bash
# Quick script to check CELERY_USER_ID configuration

echo "🔍 Checking CELERY_USER_ID Configuration"
echo ""

# Check if CELERY_USER_ID is set
if [ -z "$CELERY_USER_ID" ]; then
    echo "❌ CELERY_USER_ID is NOT set"
    echo ""
    echo "Current status:"
    echo "  - Environment variable: Not set"
    echo "  - Celery will run as: Current user ($(whoami))"
    echo ""
    echo "💡 To set CELERY_USER_ID:"
    echo "  1. In Kubernetes deployment YAML, add to env section:"
    echo "     env:"
    echo "     - name: CELERY_USER_ID"
    echo "       value: \"1000\"  # Or your desired user ID"
    echo ""
    echo "  2. Or export in shell:"
    echo "     export CELERY_USER_ID=1000"
    echo ""
    echo "  3. Or add to your .env file:"
    echo "     CELERY_USER_ID=1000"
    echo ""
    echo "⚠️  Note: If running as root (UID 0), Celery worker will run as root"
    echo "   This is generally not recommended for security reasons"
else
    echo "✅ CELERY_USER_ID is set"
    echo ""
    echo "Current configuration:"
    echo "  - Environment variable: $CELERY_USER_ID"
    
    # Check if it's a valid number
    if [[ "$CELERY_USER_ID" =~ ^[0-9]+$ ]]; then
        echo "  - Value type: Valid numeric UID"
        echo "  - UID: $CELERY_USER_ID"
        
        # Check if user exists
        if id "$CELERY_USER_ID" &>/dev/null; then
            USERNAME=$(id -nu "$CELERY_USER_ID" 2>/dev/null || echo "unknown")
            echo "  - User exists: Yes ($USERNAME)"
        else
            echo "  - User exists: No (UID $CELERY_USER_ID not found)"
            echo "  ⚠️  Warning: User ID $CELERY_USER_ID does not exist"
            echo "     Celery worker may fail to start with --uid option"
        fi
    else
        echo "  - Value type: Invalid (not a number)"
        echo "  ⚠️  Warning: CELERY_USER_ID must be a numeric UID"
        echo "     Current value: '$CELERY_USER_ID'"
    fi
fi

echo ""
echo "📋 Current User Information:"
echo "  - Current user: $(whoami)"
echo "  - Current UID: $(id -u)"
echo "  - Current GID: $(id -g)"

echo ""
echo "📋 Celery Worker Process (if running):"
if pgrep -f "celery.*worker" > /dev/null; then
    WORKER_PID=$(pgrep -f "celery.*worker" | head -1)
    WORKER_USER=$(ps -p $WORKER_PID -o user= 2>/dev/null || echo "unknown")
    WORKER_UID=$(ps -p $WORKER_PID -o uid= 2>/dev/null || echo "unknown")
    echo "  - PID: $WORKER_PID"
    echo "  - Running as user: $WORKER_USER (UID: $WORKER_UID)"
    
    if [ -n "$CELERY_USER_ID" ] && [ "$WORKER_UID" != "$CELERY_USER_ID" ]; then
        echo "  ⚠️  Warning: Worker UID ($WORKER_UID) doesn't match CELERY_USER_ID ($CELERY_USER_ID)"
    elif [ -n "$CELERY_USER_ID" ] && [ "$WORKER_UID" = "$CELERY_USER_ID" ]; then
        echo "  ✅ Worker UID matches CELERY_USER_ID"
    fi
else
    echo "  - No Celery worker process found"
fi

echo ""
echo "💡 Recommendations:"
if [ -z "$CELERY_USER_ID" ]; then
    echo "  - Set CELERY_USER_ID to a non-root user (e.g., 1000) for better security"
    echo "  - Or leave unset if you want Celery to run as the current user"
else
    if [ "$CELERY_USER_ID" = "0" ]; then
        echo "  ⚠️  CELERY_USER_ID is set to 0 (root) - not recommended for security"
        echo "     Consider using a non-root user ID"
    else
        echo "  ✅ CELERY_USER_ID is set to a non-root user ($CELERY_USER_ID)"
    fi
fi

