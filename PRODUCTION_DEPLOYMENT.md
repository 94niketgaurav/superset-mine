# Production Deployment Guide for Superset with /insights URL Prefix

This guide provides complete instructions for deploying Apache Superset in production with `/insights` URL prefix support, including Docker containerization and Kubernetes deployment.

## Overview

The production setup includes:
- ✅ Single production-ready Docker image with all dependencies
- ✅ Frontend and backend compiled together
- ✅ /insights URL prefix support
- ✅ StarRocks database connector included
- ✅ PostgreSQL, Redis, and all necessary binaries
- ✅ Environment-variable driven configuration
- ✅ Multi-service Docker Compose setup
- ✅ Complete Kubernetes manifests
- ✅ Health checks and monitoring

## Why Multiple Docker Compose Files?

The repository contains multiple docker-compose files for different purposes:
- `docker-compose.yml` - Development with hot-reloading and separate containers
- `docker-compose-non-dev.yml` - Non-development mode
- `docker-compose.production.yml` - **Our production setup** (single image)
- Others for testing, CI/CD, and specific database configurations

## Quick Start

### 1. Local Docker Build and Test

```bash
# Build the production image
./build-production.sh

# Start production environment
cp .env.production .env.production.local
# Edit .env.production.local with your settings
docker-compose -f docker-compose.production.yml --env-file .env.production.local up -d

# Access at http://localhost:8088/insights
```

### 2. Kubernetes Deployment

```bash
# Deploy to Kubernetes
./deploy-k8s.sh

# With ingress (for external access)
./deploy-k8s.sh --with-ingress

# Access via port-forward
kubectl port-forward svc/superset-service 8088:8088 -n superset-insights
```

## Production Files Overview

### Core Files
- `Dockerfile.production` - Multi-stage production Docker image
- `docker-compose.production.yml` - Complete production stack
- `custom_superset_config.py` - Environment-variable driven configuration
- `.env.production` - Production environment template

### Build & Deploy Scripts
- `build-production.sh` - Build and test Docker image
- `deploy-k8s.sh` - Deploy to Kubernetes cluster

### Kubernetes Manifests (`k8s/` directory)
- `namespace.yaml` - Kubernetes namespace
- `secrets.yaml` - Secrets and configuration
- `postgres.yaml` - PostgreSQL database
- `redis.yaml` - Redis cache
- `superset.yaml` - Superset application, workers, and initialization
- `ingress.yaml` - Nginx ingress for external access

## Configuration

### Environment Variables

All configuration is driven by environment variables:

```bash
# Security (REQUIRED in production)
SECRET_KEY=your-very-secure-secret-key-here-at-least-32-chars
DATABASE_PASSWORD=your-secure-database-password-here

# Database
DATABASE_DB=insights
DATABASE_HOST=superset-db
DATABASE_USER=insights
DATABASE_PORT=8003
DATABASE_DIALECT=postgresql

# Redis
REDIS_HOST=superset-redis
REDIS_PORT=6379

# Application
SUPERSET_PORT=8088
SUPERSET_APP_ROOT=/insights
ALLOWED_ORIGINS=https://insights.314ecorp.tech,https://your-domain.com
```

### Custom Configuration

The `custom_superset_config.py` includes:
- ✅ Environment-variable driven secrets
- ✅ /insights URL prefix support
- ✅ CORS configuration for iframe embedding
- ✅ StarRocks connector
- ✅ Production security settings
- ✅ Simplified configuration structure

## Docker Image Details

### Multi-stage Build Process
1. **Frontend Builder** - Builds React assets with `/insights` prefix
2. **Python Builder** - Installs Python dependencies and packages
3. **Production Stage** - Minimal runtime image with all compiled assets

### Included Dependencies
- ✅ Python 3.11 with all Superset dependencies
- ✅ StarRocks connector (`starrocks>=1.0.0, <1.1.0`)
- ✅ PostgreSQL connector (`psycopg2-binary`)
- ✅ All database drivers from requirements/base.txt
- ✅ Node.js frontend assets compiled with webpack
- ✅ System libraries: libpq, libsasl2, libldap, etc.

### Security Features
- ✅ Non-root user (superset:superset)
- ✅ Minimal runtime dependencies
- ✅ Health checks included
- ✅ Environment-variable secrets

## Deployment Options

### Option 1: Docker Compose (Recommended for testing)

```bash
# Production-ready compose with all services
docker-compose -f docker-compose.production.yml up -d

# Services included:
# - superset (main application)
# - superset-db (PostgreSQL)
# - superset-redis (Redis cache)
# - superset-init (database initialization)
# - superset-worker (Celery worker)
# - superset-beat (Celery scheduler)
```

### Option 2: Kubernetes (Recommended for production)

```bash
# Complete K8s deployment with:
# - Persistent volumes for data
# - Horizontal pod autoscaling ready
# - Health checks and monitoring
# - Ingress for external access
./deploy-k8s.sh --with-ingress
```

## Production Checklist

### Before Deployment
- [ ] Update `SECRET_KEY` with secure random string (32+ characters)
- [ ] Set secure `DATABASE_PASSWORD`
- [ ] Configure `ALLOWED_ORIGINS` with your domains
- [ ] Update container registry in scripts (`your-registry.com`)
- [ ] Configure TLS certificates for HTTPS
- [ ] Set up monitoring and logging

### Security Settings
- [ ] Use HTTPS in production (`SSL_REDIRECT=true`)
- [ ] Configure proper CORS origins
- [ ] Use secure database passwords
- [ ] Enable authentication (default: database auth)
- [ ] Configure session security settings

### Database Configuration
- [ ] PostgreSQL with persistent storage
- [ ] Regular database backups
- [ ] Connection pooling configured
- [ ] Database migrations run successfully

### Performance Settings
- [ ] Redis caching enabled
- [ ] Celery workers for async tasks
- [ ] Resource limits configured
- [ ] Health checks responding

## Scaling and Monitoring

### Horizontal Scaling
```bash
# Scale application pods
kubectl scale deployment superset-app --replicas=3 -n superset-insights

# Scale workers
kubectl scale deployment superset-worker --replicas=4 -n superset-insights
```

### Monitoring
```bash
# View logs
kubectl logs -f deployment/superset-app -n superset-insights
kubectl logs -f deployment/superset-worker -n superset-insights

# Check health
curl -f http://localhost:8088/health
```

### Resource Requirements

Minimum production resources:
- **Superset App**: 512Mi RAM, 250m CPU per pod
- **Workers**: 256Mi RAM, 100m CPU per pod
- **Database**: 2Gi RAM, 500m CPU
- **Redis**: 256Mi RAM, 100m CPU

## Troubleshooting

### Common Issues

1. **Assets not loading**
   ```bash
   # Rebuild with correct ASSET_BASE_URL
   export ASSET_BASE_URL="/insights"
   npm run build
   ```

2. **Database connection failed**
   ```bash
   # Check database credentials and connectivity
   kubectl logs job/superset-init -n superset-insights
   ```

3. **Permission denied errors**
   ```bash
   # Check file ownership in container
   docker exec -it superset_production_app ls -la /app/
   ```

### Debugging Commands

```bash
# Docker
docker logs superset_production_app
docker exec -it superset_production_app bash

# Kubernetes
kubectl get pods -n superset-insights
kubectl describe pod <pod-name> -n superset-insights
kubectl exec -it <pod-name> -n superset-insights -- bash
```

## Updating and Maintenance

### Rolling Updates
```bash
# Build new image
./build-production.sh v1.1.0

# Update Kubernetes deployment
kubectl set image deployment/superset-app superset=your-registry.com/superset-insights:v1.1.0 -n superset-insights
```

### Database Migrations
```bash
# Run migrations manually
kubectl exec -it deployment/superset-app -n superset-insights -- superset db upgrade
```

## Next Steps

1. **Build and test locally**: Run `./build-production.sh`
2. **Deploy to staging**: Test with Docker Compose first
3. **Configure production secrets**: Update environment variables
4. **Deploy to production**: Use Kubernetes for production deployment
5. **Set up monitoring**: Configure logging and alerting
6. **Configure backups**: Set up database and volume backups

## Support

For issues related to:
- **Apache Superset**: [Superset GitHub Issues](https://github.com/apache/superset/issues)
- **Docker**: Check container logs and ensure all environment variables are set
- **Kubernetes**: Verify cluster connectivity and resource availability
- **Configuration**: Ensure `custom_superset_config.py` environment variables match your setup