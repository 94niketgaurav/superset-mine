#!/bin/bash
# Build script for split architecture Docker images
# This builds both Flask-only and Worker+WebSocket images

set -e

REGISTRY="${DOCKER_REGISTRY:-registry.314ecorp.tech}"
FLASK_IMAGE="${REGISTRY}/superset-insights-flask:test-1"
WORKER_IMAGE="${REGISTRY}/superset-insights-worker:test-1"

echo "=========================================="
echo "Building Split Architecture Docker Images"
echo "=========================================="
echo ""

# Verify init scripts exist
echo "🔍 Verifying init scripts..."
if [ ! -f "init-and-run-flask-only.sh" ]; then
    echo "❌ ERROR: init-and-run-flask-only.sh not found!"
    exit 1
fi

if [ ! -f "init-and-run-worker-websocket.sh" ]; then
    echo "❌ ERROR: init-and-run-worker-websocket.sh not found!"
    exit 1
fi

# Make scripts executable
chmod +x init-and-run-flask-only.sh
chmod +x init-and-run-worker-websocket.sh

echo "✅ Init scripts verified"
echo ""

# Build Flask-only image
echo "🔨 Building Flask-only image..."
echo "   Image: $FLASK_IMAGE"
echo "   Dockerfile: Dockerfile.flask-only"
echo ""

docker build \
  -f Dockerfile.flask-only \
  -t "$FLASK_IMAGE" \
  --build-arg BUILDPLATFORM=linux/amd64 \
  --build-arg NODE_OPTIONS="--max_old_space_size=16384" \
  .

if [ $? -eq 0 ]; then
    echo "✅ Flask-only image built successfully"
else
    echo "❌ Flask-only image build failed"
    exit 1
fi

echo ""
echo "🔨 Building Worker + WebSocket image..."
echo "   Image: $WORKER_IMAGE"
echo "   Dockerfile: Dockerfile.worker-websocket"
echo ""

docker build \
  -f Dockerfile.worker-websocket \
  -t "$WORKER_IMAGE" \
  --build-arg BUILDPLATFORM=linux/amd64 \
  .

if [ $? -eq 0 ]; then
    echo "✅ Worker + WebSocket image built successfully"
else
    echo "❌ Worker + WebSocket image build failed"
    exit 1
fi

echo ""
echo "📤 Pushing images to registry..."
echo ""

# Push Flask image
echo "   Pushing $FLASK_IMAGE..."
docker push "$FLASK_IMAGE"

if [ $? -eq 0 ]; then
    echo "✅ Flask image pushed successfully"
else
    echo "❌ Flask image push failed"
    exit 1
fi

# Push Worker image
echo "   Pushing $WORKER_IMAGE..."
docker push "$WORKER_IMAGE"

if [ $? -eq 0 ]; then
    echo "✅ Worker image pushed successfully"
else
    echo "❌ Worker image push failed"
    exit 1
fi

echo ""
echo "=========================================="
echo "✅ All images built and pushed successfully!"
echo "=========================================="
echo ""
echo "Images:"
echo "  Flask:   $FLASK_IMAGE"
echo "  Worker:  $WORKER_IMAGE"
echo ""
echo "Next steps:"
echo "  1. Deploy to Kubernetes:"
echo "     kubectl apply -f k8s-flask-only-deployment.yaml"
echo "     kubectl apply -f k8s-worker-websocket-deployment.yaml"
echo ""
echo "  2. Verify deployments:"
echo "     kubectl get pods -n insights"
echo "     kubectl logs -n insights -l app=superset-flask"
echo "     kubectl logs -n insights -l app=superset-worker"
echo ""

