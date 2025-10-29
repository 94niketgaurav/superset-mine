# 🚨 PRODUCTION HOTFIX: Asset Path Issue

## Problem
Superset production deployment showing `SupersetApiError: Fatal error` due to incorrect asset paths.

## Root Cause
Frontend assets built without `/insights` prefix, causing 404 errors when loading CSS/JS files.

## Immediate Fix

### 1. Rebuild Frontend Assets with Correct Prefix
```bash
# In your production build environment
export ASSET_BASE_URL="/insights"
npm run build
```

### 2. Update Docker/Kubernetes Deployment
Add environment variable to your build process:
```yaml
env:
  - name: ASSET_BASE_URL
    value: "/insights"
```

### 3. Use WSGI Prefix Middleware
Ensure your production deployment uses `wsgi_with_prefix.py` instead of regular `superset run`.

## Verification
After deployment, verify:
- ✅ `https://insights.314ecorp.tech/insights/login/` loads correctly
- ✅ Static assets load from `https://insights.314ecorp.tech/insights/static/assets/*`
- ✅ No more `SupersetApiError: Fatal error`

## Files Changed
- `wsgi_with_prefix.py` - WSGI middleware for URL prefix
- `DOCKER_DEPENDENCIES.md` - Updated with ASSET_BASE_URL requirement
- `run_local_insights.sh` - Added ASSET_BASE_URL export
- `.env.local` - Added ASSET_BASE_URL setting

## Prevention
Always include `ASSET_BASE_URL="/insights"` in production builds when using URL prefixes.

---
**Created**: 2025-10-27  
**Priority**: CRITICAL  
**Status**: Ready for deployment