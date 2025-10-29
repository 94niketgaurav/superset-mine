# Local Superset Development with /insights Prefix

This setup allows you to run Superset locally with the `/insights` URL prefix while connecting to your staging database and Redis instances.

## Quick Start

### Prerequisites
- **Python 3.11** (required for compatibility):
  ```bash
  # macOS with Homebrew
  brew install python@3.11
  
  # Or with pyenv
  pyenv install 3.11.9
  ```
- **Node.js 16+** and **npm**

### Setup Steps

1. **Set the database password** (required):
   ```bash
   export DATABASE_PASSWORD="your_staging_db_password_here"
   ```

2. **Run the setup script**:
   ```bash
   ./run_local_insights.sh
   ```
   
   The script will ask you to choose between:
   
   **Option 1: Production Mode** (Recommended for most users)
   - ✅ Frontend built and optimized
   - ✅ Single server process
   - ✅ Faster startup
   - 🌐 Access: http://localhost:8088/insights/

   **Option 2: Development Mode** (For frontend development)
   - ✅ Frontend hot-reload on changes
   - ✅ Backend auto-restart on changes  
   - ✅ Both React and Flask servers
   - 🌐 Access: http://localhost:9000/insights/

3. **Default credentials**:
   - Username: `admin`
   - Password: `admin`

## Manual Setup (Alternative)

If you prefer manual setup:

1. **Set environment variables**:
   ```bash
   export DATABASE_PASSWORD="your_password"
   export SUPERSET_CONFIG_PATH=$(pwd)/custom_superset_config.py
   export PYTHONPATH="$(pwd):$PYTHONPATH"
   ```

2. **Initialize database**:
   ```bash
   superset db upgrade
   superset init
   ```

3. **Create admin user** (if needed):
   ```bash
   superset fab create-admin \
     --username admin \
     --firstname Admin \
     --lastname Admin \
     --email admin@example.com \
     --password admin
   ```

4. **Start Superset**:
   ```bash
   superset run -p 8088 --with-threads --reload --debugger
   ```

## Configuration Details

### URL Prefix
- **Local URL**: http://localhost:8088/insights/
- **APPLICATION_ROOT**: `/insights`
- **STATIC_ASSETS_PREFIX**: `/insights`

### Database Connection
- **Host**: `db-cluster-ha.postgresql.svc.cluster.local:5432`
- **Database**: `insights`
- **User**: `insights`
- **Password**: Set via `DATABASE_PASSWORD` environment variable

### Redis Connection  
- **Host**: `cache.insights.svc.cluster.local:6379`
- **Used for**: Caching, thumbnails, and data caching

### Feature Flags Enabled
- `EMBEDDED_SUPERSET`: True (for iframe integration)
- `DASHBOARD_NATIVE_FILTERS`: True
- `GLOBAL_ASYNC_QUERIES`: True
- `ENABLE_TEMPLATE_PROCESSING`: True
- `DASHBOARD_CROSS_FILTERS`: True
- `HORIZONTAL_FILTER_BAR`: True

### CORS Configuration
Configured to allow requests from:
- http://localhost:8088
- https://insights.314ecorp.tech
- https://*.okjeeves.tech

## Important Notes

1. **Database Password Security**: Never commit the database password to git. Always set it as an environment variable.

2. **Network Access**: Ensure your local machine can reach:
   - `db-cluster-ha.postgresql.svc.cluster.local:5432`
   - `cache.insights.svc.cluster.local:6379`

3. **Development Mode**: The configuration runs in development mode with debug enabled for easier troubleshooting.

4. **Virtual Environment**: Activate your Python virtual environment before running:
   ```bash
   source venv/bin/activate  # or your venv path
   ```

## Troubleshooting

### Connection Issues
- Verify network connectivity to staging hosts
- Check if DATABASE_PASSWORD is correctly set
- Ensure virtual environment is activated

### URL Prefix Issues
- All URLs should include `/insights/` prefix
- Static assets are served from `/insights/static/`
- API endpoints are at `/insights/api/`

### Database Issues
- Run `superset db upgrade` if you see migration errors
- Check database credentials and connectivity

## File Structure

```
superset/
├── custom_superset_config.py          # Main configuration file
├── run_local_insights.sh              # Setup and run script
├── .env.local                         # Environment template
└── LOCAL_SETUP_INSTRUCTIONS.md        # This file
```

## Environment Variables Reference

All staging environment variables are automatically set by `custom_superset_config.py`. You only need to set:

- `DATABASE_PASSWORD` (required)
- `SUPERSET_SECRET_KEY` (optional, for production security)

The configuration handles all other variables from your staging setup.