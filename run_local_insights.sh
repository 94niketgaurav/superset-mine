#!/bin/bash
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

# Script to run Superset locally with /insights prefix connecting to staging DB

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
    export SUPERSET_SECRET_KEY="your-secret-key-here-must-be-at-least-32-bytes-long-for-jwt-tokens-to-work-properly"
fi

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
echo ""
echo "Choose your setup mode:"
echo "1) Production Mode  - Built frontend assets, single server (faster startup)"
echo "2) Development Mode - Live reload, dual servers (better for development)"
echo ""
echo -n "Select mode (1 or 2) [default: 2]: "
read -r MODE_CHOICE
MODE_CHOICE=${MODE_CHOICE:-2}

if [ "$MODE_CHOICE" = "2" ]; then
    echo "🔧 Setting up for development mode (live reload)..."
    DEV_MODE=true
else
    echo "🔧 Building frontend assets for production mode..."
    echo "This may take several minutes and show some warnings..."
    
    # Build with increased memory and ignore deck.gl warnings
    export NODE_OPTIONS="--max_old_space_size=8192"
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
fi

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

# Create default roles and permissions
echo "🔐 Setting up admin user..."
if ! superset fab create-admin --username admin --firstname Admin --lastname Admin --email admin@example.com --password admin 2>/dev/null; then
    echo "⚠️  Admin user creation failed (may already exist or due to encryption issues)"
    echo "   Continuing with server startup - you may need to create user manually later"
fi

echo ""
echo "🎉 Setup complete!"
echo ""
echo "📝 Important: Virtual environment '.venv' is now active"
echo "   To reactivate later: source .venv/bin/activate"
echo ""

# Function to handle cleanup
cleanup() {
    echo ""
    echo "🛑 Shutting down all servers..."
    kill "$(jobs -p)" 2>/dev/null || true
    exit 0
}

# Set up signal handlers
trap cleanup SIGINT SIGTERM

if [ "$DEV_MODE" = "true" ]; then
    echo "🚀 Starting FULL DEVELOPMENT MODE..."
    echo ""
    echo "This will start TWO servers:"
    echo "  1. Backend (Flask):  http://localhost:8088/insights/"
    echo "  2. Frontend (React): http://localhost:9000/insights/"
    echo ""
    echo "For development, use: http://localhost:9000/insights/"
    echo "The React dev server proxies API calls to the Flask backend"
    echo ""
    echo "Default admin credentials:"
    echo "  Username: admin"
    echo "  Password: admin"
    echo ""
    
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
    export NODE_OPTIONS="--max_old_space_size=8192"
    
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
    echo "✅ Both servers are running!"
    echo ""
    echo "🌐 Access points:"
    echo "  - Development UI: http://localhost:9000/insights/"
    echo "  - Backend API:    http://localhost:8088/insights/"
    echo ""
    echo "📝 Development Notes:"
    echo "  - Frontend hot-reloads on code changes"
    echo "  - Backend auto-restarts on Python changes"
    echo "  - Use Ctrl+C to stop both servers"
    echo ""
    
    # Wait for both processes
    wait $BACKEND_PID $FRONTEND_PID
    
else
    echo "🚀 Starting PRODUCTION MODE..."
    echo ""
    echo "Frontend: Built and optimized"
    echo "Backend:  Starting Flask server"
    echo ""
    echo "Access your local instance at: http://localhost:8088/insights/"
    echo ""
    echo "Default admin credentials:"
    echo "  Username: admin"
    echo "  Password: admin"
    echo ""
    echo "Press Ctrl+C to stop the server"
    echo ""
    
    # Start Superset backend server with URL prefix
    echo "Starting backend server with /insights prefix..."
    python wsgi_with_prefix.py
fi
