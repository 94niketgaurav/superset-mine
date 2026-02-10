#!/bin/bash
# Version: 2025-11-14 (Flask-only version - no Celery/WebSocket)
# This script runs ONLY the Flask application (Superset web server)
# Use this for the main Superset pod in a split architecture
set -e

echo "🚀 Starting Superset Flask Application (Web Server Only)..."
echo "📋 Script version: 2025-11-14 (Flask-only)"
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
# Configuration
# ========================
export SUPERSET_CONFIG="custom_superset_config"
export PYTHONPATH="/app:$PYTHONPATH"
echo "📋 Configuration:"
echo "   Config module: $SUPERSET_CONFIG"
echo "   PYTHONPATH: $PYTHONPATH"
echo ""

# ========================
# Database Connection Wait
# ========================
echo "🔌 Waiting for database connection..."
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
# Database Migrations & Init
# ========================
# CRITICAL: Temporarily disable set -e for migrations to prevent script exit on failure
set +e

echo "📊 Running database migrations..."
superset db upgrade 2>&1 | head -50
MIGRATION_EXIT_CODE=$?

if [ $MIGRATION_EXIT_CODE -eq 0 ]; then
    echo "✅ Database migrations completed"
else
    echo "⚠️  Warning: Database migrations may have failed (exit code: $MIGRATION_EXIT_CODE)"
    echo "   Continuing anyway..."
fi

echo "🔧 Initializing Superset..."
superset init 2>&1 | head -50
INIT_EXIT_CODE=$?

if [ $INIT_EXIT_CODE -eq 0 ]; then
    echo "✅ Superset initialization completed"
else
    echo "⚠️  Warning: Superset initialization may have failed (exit code: $INIT_EXIT_CODE)"
    echo "   Continuing anyway..."
fi

# Re-enable set -e
set -e
echo ""

# ========================
# Start Flask Application
# ========================
echo "🌐 Starting Flask application on port 8088..."
echo ""

# Use gunicorn for production (better than Flask dev server)
# The wsgi_with_prefix.py handles the /insights URL prefix
exec gunicorn \
    --bind "0.0.0.0:8088" \
    --workers "${GUNICORN_WORKERS:-4}" \
    --worker-class gevent \
    --worker-connections 1000 \
    --timeout 600 \
    --keep-alive 5 \
    --max-requests 1000 \
    --max-requests-jitter 100 \
    --access-logfile - \
    --error-logfile - \
    --log-level "${SUPERSET_LOG_LEVEL:-info}" \
    --capture-output \
    "wsgi_with_prefix:application"

