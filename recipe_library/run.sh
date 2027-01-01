#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -e

bashio::log.info "Starting Recipe Library (Ingress only, port 8099)"

# /data is the app's private persistent storage, managed by Supervisor.
export RECIPE_LIBRARY_DATA_DIR=/data
exec python3 -m recipe_library
