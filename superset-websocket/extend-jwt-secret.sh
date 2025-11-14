#!/bin/bash
# Helper script to extend JWT secret to 32 bytes for WebSocket server
# This ensures the WebSocket server uses the same extended secret as Flask app

set -e

# Get original secret from environment
ORIGINAL_SECRET="${ASYNC_QUERY_JWT_SECRET:-${SECRET_KEY}}"

if [ -z "$ORIGINAL_SECRET" ]; then
    echo "ERROR: ASYNC_QUERY_JWT_SECRET or SECRET_KEY must be set"
    exit 1
fi

# Extend secret to 32 bytes using Python (same logic as Flask app)
EXTENDED_SECRET=$(python3 -c "
secret = '${ORIGINAL_SECRET}'
if len(secret) < 32:
    multiplier = (32 // len(secret)) + 1
    secret = (secret * multiplier)[:32]
print(secret)
")

# Export extended secret for WebSocket server
export JWT_SECRET="${EXTENDED_SECRET}"

echo "🔐 Extended JWT secret from ${#ORIGINAL_SECRET} to ${#EXTENDED_SECRET} bytes"

# If config.json exists, update it with extended secret
if [ -f "config.json" ]; then
    # Use Python to update JSON (more reliable than sed)
    python3 <<EOF
import json
import os

with open('config.json', 'r') as f:
    config = json.load(f)

config['jwtSecret'] = os.environ['JWT_SECRET']

with open('config.json', 'w') as f:
    json.dump(config, f, indent=2)

print("✅ Updated config.json with extended JWT secret")
EOF
fi

# Execute the original command (npm start or whatever was passed)
exec "$@"

