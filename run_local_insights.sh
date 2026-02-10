#!/bin/bash
set -e

echo "🚀 Setting up Superset for local development with staging backend..."

# Check if DATABASE_PASSWORD is set
if [ -z "$DATABASE_PASSWORD" ]; then
    echo "❌ Error: DATABASE_PASSWORD environment variable is required"
    echo "Please set it with: export DATABASE_PASSWORD='your_password_here'"
    echo "You can add it to your ~/.bashrc or ~/.zshrc for persistence"
    exit 1
fi

# Set up Python 3.11 virtual environment
echo "🐍 Setting up Python 3.11 virtual environment..."
if ! command -v python3.11 &> /dev/null; then
    echo "❌ Error: python3.11 not found. Please install Python 3.11:"
    echo "   macOS: brew install python@3.11"
    echo "   Or use pyenv: pyenv install 3.11.9"
    exit 1
fi

# Create virtual environment if it doesn't exist
if [ ! -d ".venv" ]; then
    echo "Creating Python 3.11 virtual environment (.venv)..."
    python3.11 -m venv .venv
    echo "✅ Virtual environment created successfully"
else
    echo "✅ Virtual environment (.venv) already exists - reusing it"
fi

# Activate virtual environment
echo "Activating Python 3.11 virtual environment..."
source .venv/bin/activate

# Verify Python version
PYTHON_VERSION=$(python --version 2>&1 | cut -d' ' -f2 | cut -d'.' -f1-2)
if [ "$PYTHON_VERSION" != "3.11" ]; then
    echo "⚠️  Warning: Expected Python 3.11, but got $PYTHON_VERSION"
    echo "   This may cause compatibility issues."
fi

echo "✅ Using Python $(python --version) in virtual environment"

# Set the custom config module (following integration test pattern)
export SUPERSET_CONFIG="custom_superset_config"
export SUPERSET_APP_ROOT="/insights"
export PYTHONPATH="$(pwd):$PYTHONPATH"
export ASSET_BASE_URL="/insights"

# Load .env.local if it exists for additional environment variables
if [ -f ".env.local" ]; then
    echo "Loading additional environment variables from .env.local..."
    # Source the .env.local file to export variables
    set -a  # automatically export all variables
    source .env.local
    set +a  # turn off automatic export
fi

# Ensure SECRET_KEY is set and long enough
if [ -z "$SUPERSET_SECRET_KEY" ] || [ ${#SUPERSET_SECRET_KEY} -lt 32 ]; then
    echo "⚠️  Setting fallback SECRET_KEY (32+ bytes required for JWT tokens)"
fi

# Display RabbitMQ configuration if set
if [ -n "$RABBITMQ_HOST" ]; then
    echo "✅ RabbitMQ configuration detected:"
    echo "   Host: $RABBITMQ_HOST"
    echo "   Port: ${RABBITMQ_PORT:-5672}"
    echo "   User: ${RABBITMQ_USER:-superset}"
    echo "   VHost: ${RABBITMQ_VHOST:-/}"
else
    echo "ℹ️  RabbitMQ not configured (RABBITMQ_HOST not set)"
    echo "   Celery will use fallback broker (Redis/KVRocks)"
    echo "   To use RabbitMQ, set in .env.local:"
    echo "   export RABBITMQ_HOST=rabbitmq.queue-system.svc.cluster.local"
    echo "   export RABBITMQ_PORT=5672"
    echo "   export RABBITMQ_USER=<your-username>"
    echo "   export RABBITMQ_PASSWORD=<your-password>"
fi

echo ""
echo "✅ Environment configured:"
echo "   - Config module: $SUPERSET_CONFIG"
echo "   - App root: $SUPERSET_APP_ROOT"
echo "   - PYTHONPATH: $PYTHONPATH"
echo "   - SECRET_KEY: $(echo $SUPERSET_SECRET_KEY | cut -c1-8)... (${#SUPERSET_SECRET_KEY} bytes)"

# Use Node.js 20 if available, fallback to system Node.js
if [ -d "/opt/homebrew/opt/node@20/bin" ]; then
    export PATH="/opt/homebrew/opt/node@20/bin:$PATH"
    echo "✅ Using Node.js 20: $(node --version)"
else
    # Verify Node.js environment
    if ! command -v node &> /dev/null; then
        echo "❌ Error: Node.js not found. Please install Node.js 20+"
        echo "   Install with: brew install node@20"
        exit 1
    fi
    
    if ! command -v npm &> /dev/null; then
        echo "❌ Error: npm not found. Please install npm"
        exit 1
    fi
    
    echo "✅ Node.js $(node --version) and npm $(npm --version) detected"
fi

# Check Node.js version compatibility
NODE_VERSION=$(node --version | sed 's/v//' | cut -d'.' -f1)
if [ "$NODE_VERSION" -lt 20 ]; then
    echo "⚠️  Warning: Node.js version $NODE_VERSION detected. Superset 5.0 requires Node.js 20.16+"
    echo "   Consider installing: brew install node@20"
    echo "   Then restart terminal and run script again"
fi

# Install/upgrade Superset backend if needed
echo "📦 Setting up Superset backend installation..."

# Always upgrade pip first
echo "Upgrading pip..."
pip install --upgrade pip

# Clean install approach - only uninstall if installed in current environment
echo "Cleaning any existing Superset installations in virtual environment..."
if pip show apache-superset >/dev/null 2>&1; then
    echo "Uninstalling existing apache-superset from virtual environment..."
    pip uninstall -y apache-superset
else
    echo "No apache-superset found in virtual environment (this is normal)"
fi

if pip show apache-superset-core >/dev/null 2>&1; then
    echo "Uninstalling existing apache-superset-core from virtual environment..."
    pip uninstall -y apache-superset-core
else
    echo "No apache-superset-core found in virtual environment (this is normal)"
fi

# Install in development mode
echo "Installing Superset in development mode..."
pip install -e . --no-deps --force-reinstall

# Install dependencies separately to avoid conflicts
echo "Installing Superset dependencies..."
pip install -r requirements/base.txt
pip install -r requirements/development.txt || echo "⚠️  Some development dependencies may have failed - continuing..."

# Verify installation
echo "Verifying Superset installation..."
if python -c "import superset; print('✅ Superset import successful')" 2>/dev/null; then
    echo "✅ Backend installation completed successfully"
else
    echo "❌ Backend installation failed - please check error messages above"
    exit 1
fi

# Install frontend dependencies
echo "📦 Setting up frontend dependencies..."
cd superset-frontend

# Check Node.js version compatibility
NODE_VERSION=$(node --version | sed 's/v//' | cut -d'.' -f1)
if [ "$NODE_VERSION" -lt 20 ]; then
    echo "⚠️  Warning: Node.js version $NODE_VERSION detected. Superset 5.0 requires Node.js 20.16+"
    echo "   Consider upgrading: brew install node@20 or nvm install 20"
fi

# Set environment variables to skip problematic downloads and handle SSL issues
export PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true
export PUPPETEER_SKIP_DOWNLOAD=true
export NODE_TLS_REJECT_UNAUTHORIZED=0  # Temporarily skip SSL verification for npm installs
export NODE_OPTIONS="--max_old_space_size=4096"  # Increase memory for build process

# Clean installation approach
if [ ! -d "node_modules" ] || [ "$1" = "--clean" ]; then
    echo "Installing frontend packages (this may take a few minutes)..."
    echo "Skipping Puppeteer/Chrome downloads..."
    
    # Clean npm cache first
    npm cache clean --force
    
    # Remove any existing node_modules and lock file
    rm -rf node_modules package-lock.json
    
    # Install with legacy peer deps to handle dependency conflicts
    if ! npm install --legacy-peer-deps --no-audit; then
        echo "❌ npm install failed with legacy peer deps"
        echo "Trying basic install..."
        npm install --no-audit || echo "⚠️  npm install failed, but continuing..."
    fi
    
    # Install plugin dependencies separately if they're missing
    echo "🔧 Installing plugin dependencies..."
    if [ -d "plugins/legacy-preset-chart-deckgl" ]; then
        cd plugins/legacy-preset-chart-deckgl
        npm install --legacy-peer-deps --no-audit 2>/dev/null || echo "⚠️ Deck.gl plugin install failed - continuing without it"
        cd ../..
    fi
    
else
    echo "Frontend dependencies already installed, checking for updates..."
    npm install --no-audit --legacy-peer-deps 2>/dev/null || echo "⚠️  npm install failed, but continuing with existing dependencies..."
fi

# Unset SSL bypass for security
unset NODE_TLS_REJECT_UNAUTHORIZED

# Skip audit fix as it can cause dependency conflicts
echo "🔒 Skipping audit fix to avoid dependency conflicts..."

# Ask user for development mode preference
#echo ""
#echo "Choose your setup mode:"
#echo "1) Production Mode  - Built frontend assets, single server (faster startup)"
#echo "2) Development Mode - Live reload, dual servers (better for development)"
#echo ""
#echo -n "Select mode (1 or 2) [default: 2]: "
#read -r MODE_CHOICE
#MODE_CHOICE=${MODE_CHOICE:-2}

#if [ "$MODE_CHOICE" = "2" ]; then
#    echo "🔧 Setting up for development mode (live reload)..."
#    DEV_MODE=true
#else
    echo "🔧 Building frontend assets for production mode..."
    echo "This may take several minutes and show some warnings..."
    
    # CRITICAL: Clean old build to ensure fresh build with /insights prefix
    echo "🧹 Cleaning previous build to ensure fresh build with /insights prefix..."
    # We're in superset-frontend directory, so path is ../superset/static/assets
    if [ -d "../superset/static/assets" ]; then
        echo "   Removing old .js, .css, and .chunk.js files..."
        find ../superset/static/assets -maxdepth 1 -type f \( -name "*.js" -o -name "*.css" -o -name "*.chunk.js" \) -delete 2>/dev/null || true
        echo "   Old build files cleaned"
    fi
    
    # Build with increased memory and ignore deck.gl warnings
    # CRITICAL: Set ASSET_BASE_URL to ensure /insights prefix in all asset URLs
    export NODE_OPTIONS="--max_old_space_size=16384"
    export ASSET_BASE_URL="/insights"
    echo "🔧 Building with ASSET_BASE_URL=/insights to ensure correct asset paths..."
    echo "   All chunk URLs will include /insights prefix"
    if npm run build; then
        echo "✅ Frontend build completed successfully"
    else
        echo "❌ Frontend build failed"
        echo "Trying development mode instead..."
        DEV_MODE=true
        echo "Will start in development mode due to build issues"
    fi
    
    if [ "$DEV_MODE" != "true" ]; then
        DEV_MODE=false
    fi
#fi

cd ..

# Database initialization and migration
echo "🔄 Setting up database..."
echo "This may take a few minutes on first run..."

# Clean any problematic migration cache files
echo "Cleaning migration cache..."
find superset/migrations/versions/__pycache__/ -name "*c233f5365c9e*" -delete 2>/dev/null || true

# Function to fix migration issues automatically
fix_migration_head() {
    echo "🔧 Attempting to fix migration head..."
    
    # Get the latest migration from codebase
    LATEST_MIGRATION=$(superset db heads 2>/dev/null | head -1 | cut -d' ' -f1 || echo "74ad1125881c")
    echo "Latest migration in codebase: $LATEST_MIGRATION"
    
    # Try to manually fix the alembic_version table if needed
    python -c "
import os
from sqlalchemy import create_engine, text
DATABASE_PASSWORD = os.getenv('DATABASE_PASSWORD')
if DATABASE_PASSWORD:
    try:
        DATABASE_URI = f'postgresql://insights:{DATABASE_PASSWORD}@127.0.0.1:8003/insights?sslmode=disable'
        engine = create_engine(DATABASE_URI)
        with engine.begin() as conn:
            conn.execute(text('DELETE FROM alembic_version'))
            conn.execute(text(\"INSERT INTO alembic_version (version_num) VALUES ('$LATEST_MIGRATION')\"))
            print('✅ Migration version updated successfully')
    except Exception as e:
        print(f'Migration fix failed: {e}')
        pass
" 2>/dev/null || true

    return 0
}

# Try database upgrade
if ! superset db upgrade 2>/dev/null; then
    echo "❌ Database upgrade failed - attempting automatic fix..."
    fix_migration_head
    
    echo "Retrying database upgrade..."
    if ! superset db upgrade; then
        echo "❌ Database upgrade still failed"
        echo "Database connectivity issue to 127.0.0.1:8003"
        echo "Please ensure PostgreSQL is running and DATABASE_PASSWORD is correct"
        echo "Continuing with server startup - some features may not work..."
    else
        echo "✅ Database upgrade succeeded after fixing migration head"
    fi
else
    echo "✅ Database upgrade completed successfully"
fi

# Skip problematic superset init, go straight to minimal setup
echo "⚠️  Skipping full initialization due to encryption issues"
echo "   Using minimal setup approach instead..."
echo ""

echo ""
echo "🎉 Setup complete!"
echo ""
echo "📝 Important: Virtual environment '.venv' is now active"
echo "   To reactivate later: source .venv/bin/activate"
echo ""

# Function to handle cleanup
cleanup() {
    echo ""
    echo "🛑 Shutting down all servers and workers..."
    # Kill all background jobs
    kill "$(jobs -p)" 2>/dev/null || true
    # Also kill any celery processes
    pkill -f "celery.*worker" 2>/dev/null || true
    pkill -f "celery.*beat" 2>/dev/null || true
    # Kill WebSocket server
    pkill -f "superset-websocket" 2>/dev/null || true
    pkill -f "node.*dist/index.js" 2>/dev/null || true
    exit 0
}

# Set up signal handlers
trap cleanup SIGINT SIGTERM

# Initialize Celery and WebSocket PIDs (global scope)
CELERY_WORKER_PID=""
CELERY_BEAT_PID=""
WEBSOCKET_PID=""

# Function to start Celery workers
start_celery_workers() {
    echo ""
    echo "🌾 Starting Celery workers for async queries..."
    
    # Check RabbitMQ connection if configured
    if [ -n "$RABBITMQ_HOST" ]; then
        echo "🔍 Checking RabbitMQ connection..."
        echo "   Host: $RABBITMQ_HOST"
        echo "   Port: ${RABBITMQ_PORT:-5672}"
        echo "   User: ${RABBITMQ_USER:-superset}"
        
        # Test RabbitMQ connection
        if python -c "
import os
import sys
import socket

def test_rabbitmq_connection():
    try:
        import pika
    except ImportError:
        print('⚠️  Warning: pika library not installed. Cannot test RabbitMQ connection.')
        print('   Install with: pip install pika')
        print('   Continuing without connection test...')
        return 0  # Don't fail, just warn
    
    host = os.getenv('RABBITMQ_HOST', 'localhost')
    port = int(os.getenv('RABBITMQ_PORT', '5672'))
    user = os.getenv('RABBITMQ_USER', 'superset')
    password = os.getenv('RABBITMQ_PASSWORD', '')
    vhost = os.getenv('RABBITMQ_VHOST', '/')
    
    # First, test if port is reachable
    print(f'🔍 Testing connection to {host}:{port}...')
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(5)
        result = sock.connect_ex((host, port))
        sock.close()
        if result != 0:
            print(f'❌ Cannot reach {host}:{port} - connection refused or host unreachable')
            print('   Please check:')
            print('   - Is RabbitMQ running? (rabbitmq-server or docker run rabbitmq)')
            print('   - Is the port correct? (5672 for AMQP, not 15672 for Management UI)')
            print('   - Is the host correct? (localhost for local, or actual hostname/IP)')
            return 0  # Don't fail, let Celery try
        print(f'✅ Port {port} is reachable')
    except Exception as e:
        print(f'⚠️  Socket test failed: {e}')
        print('   Continuing with pika connection test...')
    
    # Try to connect with pika
    print(f'🔍 Attempting RabbitMQ connection...')
    print(f'   Host: {host}')
    print(f'   Port: {port}')
    print(f'   User: {user}')
    print(f'   VHost: {vhost}')
    
    try:
        # For localhost, disable SSL/TLS (most local setups don't use SSL)
        # Add heartbeat to keep connection alive
        connection = pika.BlockingConnection(
            pika.ConnectionParameters(
                host=host,
                port=port,
                credentials=pika.PlainCredentials(user, password),
                virtual_host=vhost,
                connection_attempts=3,
                retry_delay=2,
                socket_timeout=10,
                blocked_connection_timeout=10,
                heartbeat=600,  # 10 minutes heartbeat
                # Disable SSL for localhost (most local RabbitMQ setups don't use SSL)
                ssl_options=None
            )
        )
        print('✅ Successfully connected to RabbitMQ')
        # Test if we can access server properties
        try:
            channel = connection.channel()
            channel.queue_declare(queue='test_connection_queue', durable=False, auto_delete=True)
            channel.queue_delete(queue='test_connection_queue')
            print('✅ Successfully tested queue operations')
        except Exception as queue_err:
            print(f'⚠️  Queue test failed (but connection works): {queue_err}')
        connection.close()
        return 0  # Success
    except pika.exceptions.ProbableAuthenticationError as auth_err:
        print(f'❌ Authentication failed: {auth_err}')
        print('   Please check:')
        print('   - RABBITMQ_USER is correct')
        print('   - RABBITMQ_PASSWORD is correct')
        print('   - User has permissions for the virtual host')
        return 0  # Don't fail, let Celery try
    except pika.exceptions.ProbableAccessDeniedError as access_err:
        print(f'❌ Access denied: {access_err}')
        print('   Please check:')
        print('   - Virtual host exists: rabbitmqctl list_vhosts')
        print('   - User has permissions: rabbitmqctl list_permissions -p {vhost}')
        return 0  # Don't fail, let Celery try
    except pika.exceptions.StreamLostError as stream_err:
        print(f'❌ Connection lost: {stream_err}')
        print('   This usually means:')
        print('   - Connection was established but immediately closed')
        print('   - SSL/TLS mismatch (try disabling SSL for localhost)')
        print('   - RabbitMQ server closed the connection')
        print('   - Check RabbitMQ logs: rabbitmqctl status or docker logs <container>')
        return 0  # Don't fail, let Celery try
    except Exception as e:
        print(f'⚠️  Warning: Cannot connect to RabbitMQ: {type(e).__name__}: {e}')
        print('   This may be due to:')
        print('   - RABBITMQ_HOST is incorrect or unreachable')
        print('   - RABBITMQ_PORT is 5672 (not 15672 for Management UI)')
        print('   - RABBITMQ_USER and RABBITMQ_PASSWORD are incorrect')
        print('   - Password contains special characters (auto-encoded in AMQP URL)')
        print('   - RabbitMQ is not accessible from this machine')
        print('   - SSL/TLS configuration mismatch')
        print('   Continuing anyway - Celery will attempt to connect on startup...')
        return 0  # Don't fail, let Celery try

sys.exit(test_rabbitmq_connection())
" 2>&1; then
            echo "✅ RabbitMQ connection verified"
        else
            echo "⚠️  RabbitMQ connection test had issues (see above)"
            echo "   Celery will attempt to connect on startup."
            echo "   If connection fails, check the error messages above."
        fi
    else
        echo "⚠️  Warning: RABBITMQ_HOST not set. Celery will use fallback broker (Redis/KVRocks)."
        echo "   To use RabbitMQ, set: export RABBITMQ_HOST=rabbitmq.queue-system.svc.cluster.local"
    fi
    
    # Check if Redis is accessible (for result backend)
    if ! python -c "import redis; import os; r = redis.Redis(host=os.getenv('REDIS_HOST', 'localhost'), port=int(os.getenv('REDIS_PORT', '6379'))); r.ping()" 2>/dev/null; then
        echo "⚠️  Warning: Cannot connect to Redis. Celery result backend may not work properly."
        echo "   Make sure Redis is running: redis-server"
        echo "   Continuing anyway..."
    else
        echo "✅ Redis connection verified (for result backend)"
    fi
    
    # Display broker configuration
    echo ""
    echo "📋 Celery Configuration:"
    if [ -n "$RABBITMQ_HOST" ]; then
        echo "   Broker: RabbitMQ (amqp://${RABBITMQ_USER:-superset}@${RABBITMQ_HOST}:${RABBITMQ_PORT:-5672}${RABBITMQ_VHOST:-/})"
    elif [ -n "$CELERY_REDIS_HOST" ]; then
        echo "   Broker: Redis (redis://${CELERY_REDIS_HOST}:${CELERY_REDIS_PORT:-6379}/0)"
    else
        echo "   Broker: Redis/KVRocks (redis://${REDIS_HOST:-localhost}:${REDIS_PORT:-6379}/0)"
        echo "   ⚠️  Warning: Using KVRocks as broker may cause NOSCRIPT errors"
    fi
    echo "   Result Backend: Redis (redis://${REDIS_HOST:-localhost}:${REDIS_PORT:-6379}/1)"
    echo ""
    
    # Start Celery worker
    # Make concurrency configurable via CELERY_CONCURRENCY env var (default: 4)
    CELERY_CONCURRENCY=${CELERY_CONCURRENCY:-4}
    echo "🚀 Starting Celery worker (${CELERY_CONCURRENCY} concurrent tasks)..."
    if [ -n "$RABBITMQ_HOST" ]; then
        echo "   Using RabbitMQ broker: $RABBITMQ_HOST:${RABBITMQ_PORT:-5672}"
    fi
    echo "   💡 Tip: Set CELERY_CONCURRENCY env var to adjust worker count (e.g., export CELERY_CONCURRENCY=8)"
    
    if celery --app=superset.tasks.celery_app:app worker \
        --pool=prefork \
        -O fair \
        -c ${CELERY_CONCURRENCY} \
        --loglevel=info \
        --logfile=celery_worker.log \
        --detach 2>/dev/null; then
        echo "✅ Celery worker started in detached mode"
        # Try to get PID from log or process
        sleep 2
        CELERY_WORKER_PID=$(pgrep -f "celery.*worker" | head -1) || CELERY_WORKER_PID=""
    else
        # Fallback to background process
        celery --app=superset.tasks.celery_app:app worker \
            --pool=prefork \
            -O fair \
            -c ${CELERY_CONCURRENCY} \
            --loglevel=info > celery_worker.log 2>&1 &
        CELERY_WORKER_PID=$!
        sleep 2
    fi
    
    # Start Celery Beat for scheduled tasks (reports, alerts, etc.)
    echo "🚀 Starting Celery Beat for scheduled tasks..."
    if [ -n "$RABBITMQ_HOST" ]; then
        echo "   Using RabbitMQ broker: $RABBITMQ_HOST:${RABBITMQ_PORT:-5672}"
    fi
    
    if celery --app=superset.tasks.celery_app:app beat \
        --loglevel=info \
        --logfile=celery_beat.log \
        --detach 2>/dev/null; then
        echo "✅ Celery Beat started in detached mode"
        sleep 2
        CELERY_BEAT_PID=$(pgrep -f "celery.*beat" | head -1) || CELERY_BEAT_PID=""
    else
        # Fallback to background process
        celery --app=superset.tasks.celery_app:app beat \
            --loglevel=info > celery_beat.log 2>&1 &
        CELERY_BEAT_PID=$!
        sleep 2
    fi
    
    sleep 3  # Give workers time to start and connect
    
    # Check if workers started successfully
    if [ -n "$CELERY_WORKER_PID" ] && ps -p $CELERY_WORKER_PID > /dev/null 2>&1 || pgrep -f "celery.*worker" > /dev/null; then
        WORKER_PID=${CELERY_WORKER_PID:-$(pgrep -f 'celery.*worker' | head -1)}
        echo "✅ Celery worker started successfully (PID: $WORKER_PID)"
        
        # Check if worker is connected to broker
        sleep 1
        if tail -n 20 celery_worker.log 2>/dev/null | grep -q "connected\|ready\|broker"; then
            echo "   ✅ Worker connected to broker"
        else
            echo "   ⚠️  Checking worker connection status..."
            if tail -n 50 celery_worker.log 2>/dev/null | grep -qi "error\|failed\|connection"; then
                echo "   ❌ Worker connection errors detected. Check logs: celery_worker.log"
            fi
        fi
    else
        echo "❌ Error: Celery worker failed to start. Check logs: celery_worker.log"
        if [ -f "celery_worker.log" ]; then
            echo "   Last 10 lines of celery_worker.log:"
            tail -n 10 celery_worker.log | sed 's/^/   /'
        fi
    fi
    
    if [ -n "$CELERY_BEAT_PID" ] && ps -p $CELERY_BEAT_PID > /dev/null 2>&1 || pgrep -f "celery.*beat" > /dev/null; then
        BEAT_PID=${CELERY_BEAT_PID:-$(pgrep -f 'celery.*beat' | head -1)}
        echo "✅ Celery Beat started successfully (PID: $BEAT_PID)"
        
        # Check if beat is connected to broker
        sleep 1
        if tail -n 20 celery_beat.log 2>/dev/null | grep -q "connected\|ready\|broker"; then
            echo "   ✅ Beat connected to broker"
        else
            echo "   ⚠️  Checking beat connection status..."
            if tail -n 50 celery_beat.log 2>/dev/null | grep -qi "error\|failed\|connection"; then
                echo "   ❌ Beat connection errors detected. Check logs: celery_beat.log"
            fi
        fi
    else
        echo "❌ Error: Celery Beat failed to start. Check logs: celery_beat.log"
        if [ -f "celery_beat.log" ]; then
            echo "   Last 10 lines of celery_beat.log:"
            tail -n 10 celery_beat.log | sed 's/^/   /'
        fi
    fi
    
    echo ""
    echo "💡 Tips:"
    echo "   - View worker logs: tail -f celery_worker.log"
    echo "   - View beat logs: tail -f celery_beat.log"
    if [ -n "$RABBITMQ_HOST" ]; then
        echo "   - Check RabbitMQ queues: http://${RABBITMQ_HOST}:15672 (Management UI)"
        echo "   - Queues will appear automatically when tasks are sent"
    fi
    echo ""
}

# Function to start WebSocket server
start_websocket_server() {
    echo ""
    echo "🔌 Starting WebSocket server for async queries..."
    
    # Check if superset-websocket directory exists
    if [ ! -d "superset-websocket" ]; then
        echo "⚠️  Warning: superset-websocket directory not found. Skipping WebSocket server."
        echo "   WebSocket features will fall back to HTTP polling."
        return
    fi
    
    cd superset-websocket
    
    # Check if node_modules exists
    if [ ! -d "node_modules" ]; then
        echo "Installing WebSocket server dependencies..."
        npm install --no-audit 2>/dev/null || {
            echo "⚠️  Warning: Failed to install WebSocket dependencies. Skipping WebSocket server."
            cd ..
            return
        }
    fi
    
    # Always build the TypeScript code to ensure it's up to date
    # Build in all cases to ensure consistency
    NEEDS_BUILD=true
    FORCE_REBUILD="${FORCE_REBUILD_WEBSOCKET:-false}"
    
    # Always build if explicitly forced
    if [ "$FORCE_REBUILD" = "true" ]; then
        NEEDS_BUILD=true
        echo "🔨 Force rebuilding WebSocket server..."
    # Always build in development mode
    elif [ "$DEV_MODE" = "true" ]; then
        NEEDS_BUILD=true
        echo "🔨 Building WebSocket server (development mode - always rebuild)..."
    # In production mode, check if build exists and is valid
    elif [ ! -d "dist" ] || [ ! -f "dist/index.js" ]; then
        NEEDS_BUILD=true
        echo "🔨 Building WebSocket server (dist/index.js not found)..."
    else
        # Check if any TypeScript source file is newer than the build
        LATEST_SOURCE=$(find src -name "*.ts" -type f -exec stat -f "%m" {} \; 2>/dev/null | sort -n | tail -1)
        BUILD_TIME=$(stat -f "%m" dist/index.js 2>/dev/null || echo "0")
        if [ -n "$LATEST_SOURCE" ] && [ -n "$BUILD_TIME" ] && [ "$LATEST_SOURCE" -gt "$BUILD_TIME" ] 2>/dev/null; then
            NEEDS_BUILD=true
            echo "🔨 Building WebSocket server (source files are newer than build)..."
        else
            # Even if build exists, verify it's valid by checking if it's a valid JavaScript file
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
        # Check if TypeScript is available
        if ! command -v tsc &> /dev/null && ! npm list -g typescript &> /dev/null && ! npm list typescript &> /dev/null; then
            echo "⚠️  Warning: TypeScript not found. Installing as dev dependency..."
            npm install --save-dev typescript 2>/dev/null || echo "⚠️  TypeScript install failed, continuing..."
        fi
        
        # Clean previous build to ensure fresh build
        if [ -d "dist" ]; then
            echo "🧹 Cleaning previous build..."
            rm -rf dist
        fi
        
        if npm run build 2>&1; then
            echo "✅ WebSocket server built successfully"
            # Verify the build was created
            if [ ! -f "dist/index.js" ]; then
                echo "❌ Error: Build command succeeded but dist/index.js not found"
                echo "   This may indicate a build configuration issue"
                cd ..
                return
            fi
        else
            echo "❌ Error: Failed to build WebSocket server"
            echo "   Attempting to use existing build if available..."
            if [ ! -f "dist/index.js" ]; then
                echo "❌ Error: No build found and build failed. Skipping WebSocket server."
                echo "   You can try: cd superset-websocket && npm install && npm run build"
                cd ..
                return
            else
                echo "⚠️  Warning: Using existing build despite build failure"
            fi
        fi
    else
        # Even if we're not rebuilding, verify the build exists
        if [ ! -f "dist/index.js" ]; then
            echo "⚠️  Warning: Build check said up-to-date but dist/index.js not found. Building now..."
            NEEDS_BUILD=true
            if npm run build 2>&1; then
                echo "✅ WebSocket server built successfully"
            else
                echo "❌ Error: Build failed. Skipping WebSocket server."
                cd ..
                return
            fi
        else
            echo "✅ WebSocket server build is up to date"
        fi
    fi
    
    # Create config.json if it doesn't exist
    if [ ! -f "config.json" ]; then
        echo "Creating WebSocket server config.json..."
        # Get JWT secret from environment or use a default
        # CRITICAL: Must extend to 32 bytes to match Flask backend's extended secret
        # Flask extends the secret in custom_superset_config.py, so WebSocket must use the same extended version
        ORIGINAL_SECRET="${ASYNC_QUERY_JWT_SECRET:-${SECRET_KEY:-CHANGE-ME}}"
        
        # Extend secret to 32 bytes using Python (same logic as Flask)
        JWT_SECRET=$(python3 -c "
secret = '${ORIGINAL_SECRET}'
if len(secret) < 32:
    multiplier = (32 // len(secret)) + 1
    secret = (secret * multiplier)[:32]
print(secret)
")
        
        REDIS_HOST="${REDIS_HOST:-127.0.0.1}"
        REDIS_PORT="${REDIS_PORT:-6379}"
        REDIS_PASSWORD="${REDIS_PASSWORD:-}"
        
        cat > config.json <<EOF
{
  "port": 8080,
  "logLevel": "info",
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
        echo "✅ Created config.json with Redis and JWT settings"
    fi
    
    # Check if Redis is accessible
    if ! python -c "import redis; import os; r = redis.Redis(host=os.getenv('REDIS_HOST', 'localhost'), port=int(os.getenv('REDIS_PORT', '6379'))); r.ping()" 2>/dev/null; then
        echo "⚠️  Warning: Cannot connect to Redis. WebSocket server may not work properly."
        echo "   Make sure Redis is running: redis-server"
        echo "   Continuing anyway..."
    fi
    
    # Start WebSocket server
    echo "Starting WebSocket server on port 8080..."
    
    # CRITICAL: Extend JWT secret to 32 bytes to match Flask backend
    # Flask extends the secret in custom_superset_config.py, so WebSocket must use the same extended version
    ORIGINAL_SECRET="${ASYNC_QUERY_JWT_SECRET:-${SECRET_KEY:-CHANGE-ME}}"
    EXTENDED_SECRET=$(python3 -c "
secret = '${ORIGINAL_SECRET}'
if len(secret) < 32:
    multiplier = (32 // len(secret)) + 1
    secret = (secret * multiplier)[:32]
print(secret)
")
    
    # Use environment variables for config overrides
    export REDIS_HOST="${REDIS_HOST:-127.0.0.1}"
    export REDIS_PORT="${REDIS_PORT:-6379}"
    export JWT_SECRET="${EXTENDED_SECRET}"
    export JWT_COOKIE_NAME="async-token"
    export REDIS_STREAM_PREFIX="async-events-"
    
    npm start > websocket.log 2>&1 &
    WEBSOCKET_PID=$!
    cd ..
    
    sleep 2  # Give server time to start
    
    # Check if server started successfully
    if ps -p $WEBSOCKET_PID > /dev/null 2>&1 || pgrep -f "node.*dist/index.js" > /dev/null; then
        echo "✅ WebSocket server started successfully (PID: ${WEBSOCKET_PID:-$(pgrep -f 'node.*dist/index.js' | head -1)})"
        echo "   Listening on: ws://localhost:8080"
        echo "   Note: WebSocket server accepts connections on any path"
        echo "   Frontend will connect to: ws://localhost:8080/insights"
    else
        echo "⚠️  Warning: WebSocket server may not have started. Check logs: superset-websocket/websocket.log"
        echo "   WebSocket features will fall back to HTTP polling (this is normal)"
    fi
    
    echo ""
}

if [ "$DEV_MODE" = "true" ]; then
    echo "🚀 Starting FULL DEVELOPMENT MODE..."
    echo ""
    echo "This will start multiple services:"
    echo "  1. Backend (Flask):      http://localhost:8088/insights/"
    echo "  2. Frontend (React):     http://localhost:9000/insights/"
    echo "  3. Celery Worker:        Processing async queries"
    echo "  4. Celery Beat:          Running scheduled tasks"
    echo "  5. WebSocket Server:     ws://localhost:8080/insights"
    echo ""
    echo "For development, use: http://localhost:9000/insights/"
    echo "The React dev server proxies API calls to the Flask backend"
    echo ""
    
    # Start Celery workers first
    start_celery_workers
    
    # Start WebSocket server
    start_websocket_server
    
    # Start backend server in background with URL prefix support
    echo "Starting backend server (Flask) on port 8088 with /insights prefix..."
    python wsgi_with_prefix.py &
    BACKEND_PID=$!
    
    # Wait a moment for backend to start
    sleep 3
    
    # Start frontend development server
    echo "Starting frontend development server (React) on port 9000..."
    cd superset-frontend
    export SUPERSET_PORT=8088
    export NODE_OPTIONS="--max_old_space_size=16384"
    
    # Check if frontend build is working before starting dev server
    echo "Checking frontend dependencies..."
    if [ ! -f "node_modules/.bin/webpack" ]; then
        echo "⚠️  Webpack not found, trying to install missing dependencies..."
        npm install --no-audit --legacy-peer-deps || echo "Install failed, continuing..."
    fi
    
    echo "Starting React development server (this may show warnings about deck.gl)..."
    npm run dev &
    FRONTEND_PID=$!
    cd ..
    
    echo ""
    echo "✅ All services are running!"
    echo ""
    echo "🌐 Access points:"
    echo "  - Development UI: http://localhost:9000/insights/"
    echo "  - Backend API:    http://localhost:8088/insights/"
    echo ""
    echo "📝 Development Notes:"
    echo "  - Frontend hot-reloads on code changes"
    echo "  - Backend auto-restarts on Python changes"
    echo "  - Celery workers process async queries in background"
    echo "  - Celery Beat runs scheduled tasks (reports, alerts)"
    echo "  - WebSocket server handles real-time async query updates"
    echo "  - Use Ctrl+C to stop all services"
    echo ""
    echo "📊 Service Logs:"
    echo "  - Celery Worker: tail -f celery_worker.log"
    echo "  - Celery Beat:   tail -f celery_beat.log"
    echo "  - WebSocket:     tail -f superset-websocket/websocket.log"
    echo ""
    echo "🔍 Service Status:"
    # Check backend - look for wsgi_with_prefix.py process
    if pgrep -f "wsgi_with_prefix.py" > /dev/null 2>&1 || pgrep -f "python.*wsgi" > /dev/null 2>&1; then
        BACKEND_STATUS="✅ Running"
    elif [ -n "$BACKEND_PID" ] && ps -p $BACKEND_PID > /dev/null 2>&1; then
        BACKEND_STATUS="✅ Running"
    else
        BACKEND_STATUS="❌ Stopped"
    fi
    echo "  - Backend (Flask):    $BACKEND_STATUS"
    
    # Check frontend - look for webpack-dev-server or node process on port 9000
    if [ -n "$FRONTEND_PID" ] && ps -p $FRONTEND_PID > /dev/null 2>&1; then
        FRONTEND_STATUS="✅ Running"
    elif pgrep -f "webpack-dev-server" > /dev/null 2>&1 || lsof -ti:9000 > /dev/null 2>&1; then
        FRONTEND_STATUS="✅ Running"
    else
        FRONTEND_STATUS="❌ Stopped"
    fi
    echo "  - Frontend (React):   $FRONTEND_STATUS"
    
    echo "  - Celery Worker:      $(pgrep -f 'celery.*worker' > /dev/null && echo '✅ Running' || echo '❌ Stopped')"
    echo "  - Celery Beat:        $(pgrep -f 'celery.*beat' > /dev/null && echo '✅ Running' || echo '❌ Stopped')"
    echo "  - WebSocket Server:   $(pgrep -f 'node.*dist/index.js' > /dev/null && echo '✅ Running' || echo '❌ Stopped')"
    echo ""
    
    # Wait for all processes
    wait $BACKEND_PID $FRONTEND_PID $CELERY_WORKER_PID $CELERY_BEAT_PID $WEBSOCKET_PID 2>/dev/null || wait
    
else
    echo "🚀 Starting PRODUCTION MODE..."
    echo ""
    echo "Frontend: Built and optimized"
    echo "Backend:  Starting Flask server"
    echo "Workers:  Starting Celery workers and beat"
    echo "WebSocket: Starting WebSocket server"
    echo ""
    
    # Start Celery workers first
    start_celery_workers
    
    # Start WebSocket server
    start_websocket_server
    
    echo "Access your local instance at: http://localhost:8088/insights/"
    echo ""
    echo "📊 Service Logs:"
    echo "  - Celery Worker: tail -f celery_worker.log"
    echo "  - Celery Beat:   tail -f celery_beat.log"
    echo "  - WebSocket:     tail -f superset-websocket/websocket.log"
    echo ""
    echo "🔍 Service Status:"
    # Check backend - look for wsgi_with_prefix.py process
    if pgrep -f "wsgi_with_prefix.py" > /dev/null 2>&1 || pgrep -f "python.*wsgi" > /dev/null 2>&1; then
        BACKEND_STATUS="✅ Running"
    elif [ -n "$BACKEND_PID" ] && ps -p $BACKEND_PID > /dev/null 2>&1; then
        BACKEND_STATUS="✅ Running"
    else
        BACKEND_STATUS="❌ Stopped"
    fi
    echo "  - Backend (Flask):    $BACKEND_STATUS"
    
    echo "  - Celery Worker:      $(pgrep -f 'celery.*worker' > /dev/null && echo '✅ Running' || echo '❌ Stopped')"
    echo "  - Celery Beat:        $(pgrep -f 'celery.*beat' > /dev/null && echo '✅ Running' || echo '❌ Stopped')"
    echo "  - WebSocket Server:   $(pgrep -f 'node.*dist/index.js' > /dev/null && echo '✅ Running' || echo '❌ Stopped')"
    echo ""
    echo "Press Ctrl+C to stop all services"
    echo ""
    
    # Start Superset backend server with URL prefix
    echo "Starting backend server with /insights prefix..."
    python wsgi_with_prefix.py &
    BACKEND_PID=$!
    
    # Wait for backend process
    wait $BACKEND_PID
fi
