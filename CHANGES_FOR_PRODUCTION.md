# Changes Summary for Production Deployment

This document tracks all changes made in `run_local_insights.sh` that need to be reflected in production deployments.

## Changes Made

### 1. JWT Secret Extension Logic
**Location**: `custom_superset_config.py` lines 519-531

**What it does**: Extends `ASYNC_QUERY_JWT_SECRET` (or `SECRET_KEY`) to 32 bytes if it's shorter than 32 bytes.

**Production Impact**: 
- ✅ Already in `custom_superset_config.py` - Flask pod will use this
- ⚠️ **MUST** be implemented in WebSocket pod (see PRODUCTION_ARCHITECTURE.md)

### 2. Celery Workers
**Location**: `run_local_insights.sh` lines 316-386

**What it does**: Starts Celery worker and Celery Beat processes.

**Production Impact**:
- ✅ Handled by separate pods (`deployment-worker.yaml` and `deployment-beat.yaml`)
- ✅ No changes needed to `init-and-run.sh` (correctly only starts Flask app)

### 3. WebSocket Server
**Location**: `run_local_insights.sh` lines 388-516

**What it does**:
- Builds TypeScript code if needed
- Creates `config.json` with extended JWT secret
- Starts Node.js WebSocket server

**Production Impact**:
- ✅ Handled by separate pod (`deployment-ws.yaml`)
- ⚠️ **CRITICAL**: WebSocket pod must extend JWT secret using same logic
- ⚠️ WebSocket pod needs to build TypeScript or use pre-built image

### 4. API Logging
**Location**: 
- `custom_superset_config.py` - Flask `@app.before_request` hook
- `SupersetClientClass.ts` - Frontend API call logging
- `setupClient.ts` - Base URL validation

**Production Impact**:
- ✅ Already in code - will work in production
- ℹ️ Consider disabling verbose logging in production (use log levels)

## What `init-and-run.sh` Should Do

✅ **CORRECT** - Current `init-and-run.sh`:
- Only starts Flask app
- Handles database migrations
- Initializes Superset
- Uses `wsgi_with_prefix.py`

❌ **SHOULD NOT** do:
- Start Celery workers (separate pod)
- Start Celery Beat (separate pod)
- Start WebSocket server (separate pod)

## Production Pod Responsibilities

### Superset Pod (`init-and-run.sh`)
- ✅ Start Flask app only
- ✅ Database migrations
- ✅ Superset initialization
- ✅ Health checks

### Celery Worker Pod
- ✅ Run `celery worker` command
- ✅ Process async queries
- ✅ Scale horizontally

### Celery Beat Pod
- ✅ Run `celery beat` command
- ✅ Schedule periodic tasks
- ✅ Only 1 replica (singleton)

### WebSocket Pod
- ✅ Run Node.js WebSocket server
- ⚠️ **MUST** extend JWT secret to 32 bytes
- ✅ Verify JWT tokens
- ✅ Scale horizontally

## Action Items for Production

1. ✅ Verify `init-and-run.sh` only starts Flask app (already correct)
2. ⚠️ Implement JWT secret extension in WebSocket pod startup
3. ✅ Verify Celery worker pod uses correct command
4. ✅ Verify Celery Beat pod is singleton (1 replica)
5. ✅ Verify all pods share same Redis and database connections
6. ✅ Verify all pods use same extended JWT secret

## WebSocket Pod JWT Secret Extension

The WebSocket pod MUST extend the JWT secret using the same logic as Flask. See `PRODUCTION_ARCHITECTURE.md` for implementation options.

**Extension Logic** (must match Flask):
```python
def extend_secret_to_32_bytes(secret: str) -> str:
    if len(secret) >= 32:
        return secret
    multiplier = (32 // len(secret)) + 1
    return (secret * multiplier)[:32]
```

**Current Implementation in `run_local_insights.sh`**:
```bash
ORIGINAL_SECRET="${ASYNC_QUERY_JWT_SECRET:-${SECRET_KEY:-CHANGE-ME}}"
EXTENDED_SECRET=$(python3 -c "
secret = '${ORIGINAL_SECRET}'
if len(secret) < 32:
    multiplier = (32 // len(secret)) + 1
    secret = (secret * multiplier)[:32]
print(secret)
")
export JWT_SECRET="${EXTENDED_SECRET}"
```

This same logic must be applied in the WebSocket pod.

