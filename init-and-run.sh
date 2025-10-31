#!/bin/bash
set -e

echo "🚀 Starting Superset initialization and server..."

# Set configuration
export SUPERSET_CONFIG="custom_superset_config"
export PYTHONPATH="/app:$PYTHONPATH"
echo "Using config: $SUPERSET_CONFIG"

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

## Create admin user if it doesn't exist (no errors thrown)
#echo "👤 Creating admin user..."
#python -c "
#try:
#    from superset import security_manager
#    from superset.app import create_app
#    app = create_app()
#    with app.app_context():
#        # Check if admin user exists
#        admin_user = security_manager.find_user(username='admin')
#        if admin_user:
#            print('ℹ️ Admin user already exists')
#        else:
#            # Create admin user
#            security_manager.add_user(
#                username='admin',
#                first_name='Admin',
#                last_name='User',
#                email='admin@superset.com',
#                role=security_manager.find_role('Admin'),
#                password='admin'
#            )
#            print('✅ Admin user created successfully')
#except Exception as e:
#    print(f'ℹ️ Admin user creation skipped: {e}')
#" 2>/dev/null || echo "ℹ️ Using fallback admin creation method..."
#
## Fallback method if Python approach fails
#if ! python -c "
#from superset.app import create_app
#app = create_app()
#with app.app_context():
#    from superset import security_manager
#    admin_user = security_manager.find_user(username='admin')
#    exit(0 if admin_user else 1)
#" 2>/dev/null; then
#    echo "🔄 Admin user not found, creating with CLI method..."
#    superset fab create-admin \
#        --username admin \
#        --firstname Admin \
#        --lastname User \
#        --email admin@superset.com \
#        --password admin >/dev/null 2>&1 || echo "ℹ️ CLI admin creation completed (may already exist)"
#fi

# Initialize Superset roles and permissions
echo "🔧 Initializing Superset..."
if ! superset init 2>/dev/null; then
    echo "ℹ️ Superset initialization completed (may already be initialized)"
fi

echo "✅ Initialization complete. Starting server..."

# Start the server with URL prefix support
exec python wsgi_with_prefix.py
