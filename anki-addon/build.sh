#!/bin/sh
# Builds dist/claude_connector.ankiaddon (install via Anki: Tools → Add-ons → Install from file).
set -e
cd "$(dirname "$0")/claude_connector"
mkdir -p ../dist
rm -f ../dist/claude_connector.ankiaddon
zip -qr ../dist/claude_connector.ankiaddon . -x "user_files/*" -x "__pycache__/*" -x "*.pyc" -x ".DS_Store"
echo "built anki-addon/dist/claude_connector.ankiaddon"
