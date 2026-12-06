#!/usr/bin/env bash
# Builds PUPPYTRINITY.exe (Windows) and puppytrinity-launcher (Linux) with the app embedded.
set -e
cd "$(dirname "$0")"
rm -rf payload && mkdir -p payload
cp -r ../puppytrinity payload/ && cp ../requirements.txt payload/
find payload -name __pycache__ -prune -exec rm -rf {} +
GOOS=windows GOARCH=amd64 go build -trimpath -ldflags "-s -w -H=windowsgui" -o ../dist/PUPPYTRINITY.exe .
GOOS=linux GOARCH=amd64 go build -trimpath -ldflags "-s -w" -o ../dist/puppytrinity-launcher .
GOOS=windows go vet .
rm -rf payload
ls -la ../dist
