#!/usr/bin/env bash
# Packs the app for AWS Lambda into build/lambda.zip. Build the web pages first: (cd frontend && npm ci && npm run build)
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf build && mkdir -p build/package
# Lambda runs Linux on x86, so ask for those versions whatever computer this runs on.
python -m pip install --quiet --no-compile --target build/package --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 \
  --python-version 3.13 --only-binary=:all: -r requirements.txt
cp -r backend data build/package/
mkdir -p build/package/frontend && cp -r frontend/dist build/package/frontend/
rm -rf build/package/backend/tests build/package/bin
find build/package -name __pycache__ -type d -prune -exec rm -rf {} +
(cd build/package && zip -qr -9 ../lambda.zip .)
echo "Package: $(du -m build/lambda.zip | cut -f1) MB zipped, $(du -sm build/package | cut -f1) MB unzipped (Lambda allows 50 and 250)"
