#!/bin/bash
# Build script for the combined Superset Docker image
#
# Usage:
#   ./build-combined-image.sh [TAG] [PLATFORM] [--no-cache]
#   ./build-combined-image.sh prefix-path-fixed-url-test-1 linux/amd64 --no-cache
#   ./build-combined-image.sh prefix-path-fixed-url-test-1  # Uses defaults

set -e

IMAGE_NAME="superset-insights"
IMAGE_TAG="${1:-prefix-path-fixed-url-test-1}"
PLATFORM="${2:-linux/amd64}"

# Check if --no-cache flag is provided
NO_CACHE=""
if [[ "$*" == *"--no-cache"* ]]; then
  NO_CACHE="--no-cache"
  echo "🔨 Building combined Superset image (WITHOUT cache)..."
else
  echo "🔨 Building combined Superset image (WITH cache)..."
fi

echo "   Image: ${IMAGE_NAME}:${IMAGE_TAG}"
echo "   Platform: ${PLATFORM}"
if [ -n "$NO_CACHE" ]; then
  echo "   Cache: Disabled (fresh build)"
else
  echo "   Cache: Enabled (faster build)"
fi
echo ""

# Build the Docker image
# Note: Increase NODE_OPTIONS if you have more RAM available in Docker Desktop
# Recommended: Set Docker Desktop memory to at least 8GB (preferably 16GB)
docker build \
  --platform="${PLATFORM}" \
  ${NO_CACHE} \
  --build-arg NODE_OPTIONS="--max_old_space_size=16384" \
  -t "${IMAGE_NAME}:${IMAGE_TAG}" \
  -f Dockerfile.combined \
  .

echo ""
echo "✅ Build completed successfully!"
echo ""

# Registry configuration
REGISTRY="registry.314ecorp.tech"
FULL_IMAGE_NAME="${REGISTRY}/${IMAGE_NAME}:${IMAGE_TAG}"

echo "📦 To tag and push to registry:"
echo "  docker tag ${IMAGE_NAME}:${IMAGE_TAG} ${FULL_IMAGE_NAME}"
echo "  docker push ${FULL_IMAGE_NAME}"
echo ""

# Check if user wants to push (optional - can be added as parameter)
if [[ "$*" == *"--push"* ]]; then
  echo "🏷️  Tagging image for registry..."
  docker tag ${IMAGE_NAME}:${IMAGE_TAG} ${FULL_IMAGE_NAME}
  
  echo "📤 Pushing image to registry..."
  docker push ${FULL_IMAGE_NAME}
  
  echo ""
  echo "✅ Image pushed successfully!"
  echo "   Image: ${FULL_IMAGE_NAME}"
  echo ""
  echo "🚀 You can now apply the deployment:"
  echo "   kubectl apply -f k8s-combined-deployment-updated.yaml"
fi

