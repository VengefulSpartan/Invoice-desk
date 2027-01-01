#!/usr/bin/env bash
# Releases build/lambda.zip to AWS, tries the live site, and goes back to the old version if it does not work.
# Needs APP_URL and a signed-in AWS command line. GitHub Actions runs this after the tests pass.
set -euo pipefail
ZIP="$(dirname "$0")/../build/lambda.zip"
: "${APP_URL:?}"

upload() {     # prints the number of the new version
  aws lambda update-function-code --function-name "invoice-desk-$1" --zip-file "fileb://$ZIP" > /dev/null
  aws lambda wait function-updated-v2 --function-name "invoice-desk-$1"
  aws lambda publish-version --function-name "invoice-desk-$1" --query Version --output text
}
live_version() { aws lambda get-alias --function-name "invoice-desk-$1" --name live --query FunctionVersion --output text; }
go_live() { aws lambda update-alias --function-name "invoice-desk-$1" --name live --function-version "$2" --query FunctionVersion --output text; }

old_web=$(live_version web)
old_worker=$(live_version worker)
new_worker=$(upload worker)
new_web=$(upload web)
aws lambda wait published-version-active --function-name invoice-desk-worker --qualifier "$new_worker"
aws lambda wait published-version-active --function-name invoice-desk-web --qualifier "$new_web"

echo "Updating the database"
error=$(aws lambda invoke --function-name invoice-desk-worker --qualifier "$new_worker" --cli-binary-format raw-in-base64-out \
  --payload '{"task": "migrate"}' --query FunctionError --output text /tmp/migrate.json)
if [ "$error" != None ]; then
  echo "The database update failed, so nothing was released:"
  cat /tmp/migrate.json
  exit 1
fi

go_live worker "$new_worker"
go_live web "$new_web"

echo "Trying the live site"
for _ in 1 2 3; do
  if curl --fail --silent --show-error --max-time 30 -X POST "$APP_URL/api/session" > /dev/null &&
     curl --fail --silent --show-error --max-time 30 "$APP_URL/" | grep -q "Invoice Desk"; then
    echo "Released web version $new_web and worker version $new_worker: $APP_URL"
    exit 0
  fi
  sleep 5
done

echo "The new version does not work. Going back to web version $old_web and worker version $old_worker."
go_live web "$old_web"
go_live worker "$old_worker"
exit 1
