#!/bin/sh
set -eu
umask 077
while [ ! -f /run/setup/pocket-origin ]; do sleep 1; done
APP_URL=$(cat /run/setup/pocket-origin)
export APP_URL
if [ ! -f /app/data/encryption.key ]; then head -c 32 /dev/urandom | base64 > /app/data/encryption.key; fi
export ENCRYPTION_KEY_FILE=/app/data/encryption.key
exec /app/pocket-id
