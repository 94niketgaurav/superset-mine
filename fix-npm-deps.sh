#!/bin/bash
#
# Fix npm dependency issues for Superset frontend
#

set -e

echo "🔧 Fixing npm dependency conflicts..."

cd superset-frontend

echo "🧹 Cleaning npm cache and node_modules..."
npm cache clean --force
rm -rf node_modules package-lock.json

echo "📦 Reinstalling with legacy peer deps..."
export NODE_OPTIONS="--max_old_space_size=16384"
npm install --legacy-peer-deps --no-audit

echo "✅ Dependencies fixed! You can now run the build script."

cd ..