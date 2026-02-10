#!/bin/bash
#
# Production Build Script for Superset with /insights URL prefix
#
# Usage:
#   ./build-production.sh [IMAGE_NAME] [IMAGE_TAG] [--no-push]
#   
# Examples:
#   ./build-production.sh                        # insights:latest
#   ./build-production.sh superset v1.2.0       # superset:v1.2.0  
#   ./build-production.sh insights latest        # insights:latest
#   ./build-production.sh insights test --no-push  # Build only, don't push
#
# Registry credentials will be prompted after build is complete
#

set -e

echo "🚀 Building Production Superset Docker Image..."

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Check if required files exist
echo -e "${YELLOW}Checking required files...${NC}"
if [ ! -f "Dockerfile.production" ]; then
    echo -e "${RED}❌ Dockerfile.production not found${NC}"
    exit 1
fi

if [ ! -f "custom_superset_config.py" ]; then
    echo -e "${RED}❌ custom_superset_config.py not found${NC}"
    exit 1
fi

echo -e "${GREEN}✅ All required files found${NC}"

# Build frontend first with /insights prefix
echo -e "${YELLOW}Building frontend with /insights URL prefix...${NC}"
cd superset-frontend
export ASSET_BASE_URL="/insights"
export NODE_OPTIONS="--max_old_space_size=16384"

# Install with legacy peer deps to resolve dependency conflicts
echo -e "${YELLOW}Installing frontend dependencies (resolving peer dependency conflicts)...${NC}"
if ! npm install --legacy-peer-deps --no-audit; then
    echo -e "${RED}❌ Frontend dependency installation failed${NC}"
    echo -e "${YELLOW}Trying with --force flag...${NC}"
    if ! npm install --legacy-peer-deps --no-audit --force; then
        echo -e "${RED}❌ Frontend dependency installation failed with all methods${NC}"
        echo "This is usually due to:"
        echo "1. Network issues"
        echo "2. Node.js version incompatibility (requires Node.js 20+)"
        echo "3. npm cache corruption"
        echo ""
        echo "Try these fixes:"
        echo "  npm cache clean --force"
        echo "  rm -rf node_modules package-lock.json"
        echo "  npm install --legacy-peer-deps --no-audit"
        exit 1
    fi
fi

echo -e "${YELLOW}Building frontend bundle...${NC}"
if ! npm run build; then
    echo -e "${RED}❌ Frontend build failed${NC}"
    echo "This is usually due to:"
    echo "1. Insufficient memory (increase NODE_OPTIONS memory)"
    echo "2. TypeScript errors"
    echo "3. Missing dependencies"
    exit 1
fi
cd ..

echo -e "${GREEN}✅ Frontend built successfully${NC}"

# Build Docker image
echo -e "${YELLOW}Building Docker image...${NC}"
docker build -f Dockerfile.production -t superset-insights:latest .

echo -e "${GREEN}✅ Docker image built successfully${NC}"

# Parse arguments with defaults
IMAGE_NAME=${1:-insights}
IMAGE_TAG=${2:-latest}
SKIP_PUSH=false

# Check for --no-push flag in any position
for arg in "$@"; do
    if [ "$arg" = "--no-push" ]; then
        SKIP_PUSH=true
        break
    fi
done

echo "📋 Build Configuration:"
echo "   Image Name: $IMAGE_NAME"  
echo "   Image Tag: $IMAGE_TAG"
if [ "$SKIP_PUSH" = "true" ]; then
    echo "   Push: No (--no-push specified)"
else
    echo "   Push: Yes (registry details will be prompted)"
fi
echo ""

# Docker registry login and push (unless --no-push is specified)
if [ "$SKIP_PUSH" = "true" ]; then
    echo -e "${YELLOW}⏭️ Skipping push (--no-push flag specified)${NC}"
    echo -e "${GREEN}🎉 Production build completed successfully!${NC}"
    echo ""
    echo "Image built locally: superset-insights:latest"
    echo "To tag and push manually:"
    echo "  docker tag superset-insights:latest YOUR_REGISTRY/$IMAGE_NAME:$IMAGE_TAG"
    echo "  docker push YOUR_REGISTRY/$IMAGE_NAME:$IMAGE_TAG"
else
    echo -e "${GREEN}✅ Docker image built successfully!${NC}"
    echo ""
    echo -e "${YELLOW}📋 Registry Information Required${NC}"
    echo ""
    
    # Prompt for registry details
    read -p "Enter Docker Registry URL (e.g., registry.314ecorp.tech): " REGISTRY
    if [ -z "$REGISTRY" ]; then
        echo -e "${RED}❌ Registry URL is required${NC}"
        exit 1
    fi
    
    read -p "Enter Registry Username: " REGISTRY_USER
    if [ -z "$REGISTRY_USER" ]; then
        echo -e "${RED}❌ Username is required${NC}"
        exit 1
    fi
    
    echo -n "Enter Registry Password: "
    read -s REGISTRY_PASSWORD
    echo ""
    
    if [ -z "$REGISTRY_PASSWORD" ]; then
        echo -e "${RED}❌ Password is required${NC}"
        exit 1
    fi
    
    echo ""
    echo -e "${YELLOW}Tagging image for registry...${NC}"
    docker tag superset-insights:latest $REGISTRY/$IMAGE_NAME:$IMAGE_TAG
    echo -e "${GREEN}✅ Image tagged as $REGISTRY/$IMAGE_NAME:$IMAGE_TAG${NC}"
    
    # Login to registry with provided credentials
    echo -e "${YELLOW}Logging into Docker registry...${NC}"
    if ! echo "$REGISTRY_PASSWORD" | docker login $REGISTRY --username "$REGISTRY_USER" --password-stdin; then
        echo -e "${RED}❌ Docker login failed${NC}"
        echo "Please check your credentials and registry URL"
        exit 1
    fi

    echo -e "${GREEN}✅ Successfully logged into registry${NC}"

    # Push the image
    echo -e "${YELLOW}Pushing image to registry...${NC}"
    if ! docker push $REGISTRY/$IMAGE_NAME:$IMAGE_TAG; then
        echo -e "${RED}❌ Docker push failed${NC}"
        exit 1
    fi

    echo -e "${GREEN}✅ Image pushed successfully to $REGISTRY/$IMAGE_NAME:$IMAGE_TAG${NC}"

    echo -e "${GREEN}🎉 Production build and push completed successfully!${NC}"
    echo ""
    echo "Next steps:"
    echo "1. Update your Kubernetes deployment YAML with image: $REGISTRY/$IMAGE_NAME:$IMAGE_TAG"
    echo "2. Deploy to Kubernetes: kubectl apply -f your-deployment.yaml"
    echo ""
    echo "Image ready for Kubernetes deployment!"
    
    # Clear password from memory
    unset REGISTRY_PASSWORD
fi
