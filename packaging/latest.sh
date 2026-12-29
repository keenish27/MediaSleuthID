#!/bin/sh
# Where a build finds the parts of the latest release: sh packaging/latest.sh amd64|arm64
version=$(sed -n 's/.*mediasleuthid:\([0-9.]*\)@.*/\1/p' umbrel/mediasleuth-id/docker-compose.yml)
echo "type=registry,ref=ghcr.io/keenish27/mediasleuthid:$version-$1"
