#!/bin/zsh
# Starts the server inside a built app and checks that it answers. Usage: smoke_test.sh path/to/ProPrint.app
set -euo pipefail
export PROPRINT_PORT=18790
T=$(mktemp -d)
mkfifo $T/in
$1/Contents/Resources/backend/proprint-server < $T/in > $T/log 2>&1 &
pid=$!
exec 3> $T/in   # the server stops when this closes
trap 'exec 3>&-; kill $pid 2>/dev/null || true; rm -rf $T' EXIT
url=http://127.0.0.1:$PROPRINT_PORT
if curl -fsS --retry 30 --retry-delay 1 --retry-connrefused -o $T/page $url/ && grep -q "<title>ProPrint" $T/page &&
   curl -fsS $url/api/init | grep -q '"queues"' && kill -0 $pid; then
  echo "Server OK"
else
  cat $T/log; exit 1
fi
