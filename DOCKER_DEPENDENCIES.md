# Docker Production Build - Additional Dependencies

This document tracks all additional frontend packages that were installed to fix build errors and need to be included in the production Docker image.

## Frontend Package Additions

These packages were added to `superset-frontend/package.json` during local development setup and must be included in the Docker build:

### Added Dependencies (in package.json dependencies section):

1. **@react-spring/web**: `^10.0.3`
   - **Purpose**: Fixes visx animation components
   - **Errors Fixed**: 
     - `@visx/react-spring/lib/axis/AnimatedTicks.js`
     - `@visx/xychart/esm/components/annotation/AnimatedAnnotation.js`
     - `@visx/xychart/esm/components/series/private/AnimatedBars.js`
     - `@visx/xychart/esm/components/series/private/AnimatedGlyphs.js`
     - `@visx/xychart/esm/components/series/private/AnimatedPath.js`

2. **global-box**: `^2.0.2`
   - **Purpose**: Fixes encodable registry components
   - **Errors Fixed**:
     - `@encodable/registry/esm/models/Registry.js`
     - `encodable/esm/options/Encodable.js`

3. **currencyformatter.js**: `^2.2.0`
   - **Purpose**: Fixes handlebars currency formatting helpers
   - **Errors Fixed**:
     - `just-handlebars-helpers/lib/helpers/formatters.js`

4. **@deck.gl/widgets**: `^9.2.2`
   - **Purpose**: Fixes deck.gl React widget components
   - **Errors Fixed**:
     - All `@deck.gl/react/dist/widgets/*.js` files:
       - compass-widget.js
       - context-menu-widget.js  
       - fullscreen-widget.js
       - geocoder-widget.js
       - info-widget.js
       - loading-widget.js
       - reset-view-widget.js
       - scale-widget.js
       - screenshot-widget.js
       - splitter-widget.js
       - theme-widget.js
       - zoom-widget.js

## Backend Configuration

### Python Environment:
- **Flask-AppBuilder**: Downgraded to `4.5.5` (compatible version, was trying 5.0.1)
- **Node.js Version**: `20.19.5` (required for Superset 5.0)
- **Database Migration**: Fixed by stamping to head `74ad1125881c`

## Docker Build Instructions

When creating the production Docker image, ensure:

1. **Node.js Version**: Use Node.js 20.16+ (we tested with 20.19.5)
2. **Frontend Dependencies**: All four additional packages above are automatically included in package.json
3. **Build Environment Variables**:
   ```bash
   PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true
   PUPPETEER_SKIP_DOWNLOAD=true  
   NODE_OPTIONS="--max_old_space_size=8192"
   ASSET_BASE_URL="/insights"
   NODE_TLS_REJECT_UNAUTHORIZED=0  # Temporary for npm install
   ```
4. **npm Install Commands**:
   ```bash
   npm cache clean --force
   npm install --legacy-peer-deps --no-audit
   # Verify additional packages are installed
   npm list @react-spring/web global-box currencyformatter.js @deck.gl/widgets
   ```
5. **Flask-AppBuilder Version**: Ensure backend uses Flask-AppBuilder 4.5.5, not 5.0+

### Complete Build Process:
```bash
# Use the provided build script
chmod +x build-production.sh
./build-production.sh

# Or use Docker
docker build -f Dockerfile.insights -t superset-insights:latest .
docker-compose -f docker-compose.insights.yml up
```

## Configuration Files Modified

1. **custom_superset_config.py**: 
   - URL prefix configuration (`APPLICATION_ROOT = "/insights"`)
   - Staging database connection with encryption key
   - CORS and iframe embedding settings
   - CSP warning disabled (`CONTENT_SECURITY_POLICY_WARNING = False`)

2. **run_local_insights.sh**:
   - Node.js 20 path detection
   - Enhanced error handling
   - Frontend dependency installation improvements
   - Automatic migration cache cleanup (prevents c233f5365c9e errors)
   - Database migration head auto-repair functionality
   - Uses custom WSGI application for URL prefix support

3. **wsgi_with_prefix.py** (NEW):
   - Custom WSGI application with DispatcherMiddleware
   - Handles `/insights` URL prefix for all routes including login
   - Serves static assets under the prefix
   - Compatible with both development and production
   - Fixes Werkzeug import compatibility

## Production Docker Considerations

- The frontend build process may show warnings (Babel deprecations, Less warnings) but these are non-critical
- Database migration head should be stamped to `74ad1125881c` or latest
- SSL certificates may need bypass during npm install: `NODE_TLS_REJECT_UNAUTHORIZED=0`
- Memory allocation for build: `NODE_OPTIONS="--max_old_space_size=8192"`

## ⚠️ CRITICAL: Asset Path Configuration

**IMPORTANT**: The production deployment MUST include `ASSET_BASE_URL="/insights"` environment variable during the webpack build process. Without this, static assets (CSS, JS) will be served from `/static/assets/` instead of `/insights/static/assets/`, causing the frontend to fail with `SupersetApiError: Fatal error`.

### Docker Build Commands:
```bash
# Frontend build with correct asset paths
ENV ASSET_BASE_URL="/insights"
RUN npm run build

# Backend with WSGI prefix support  
COPY wsgi_with_prefix.py /app/
CMD ["python", "/app/wsgi_with_prefix.py"]
```

---

**Last Updated**: 2025-10-27
**Superset Version**: 5.0.0  
**Frontend Build Status**: ✅ Working with all dependencies resolved
**Backend Status**: ✅ Running with Flask-AppBuilder 4.5.5