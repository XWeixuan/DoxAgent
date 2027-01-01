#!/bin/sh
set -eu
# Use the currently accepted Scheduler image, preserving release-owner lineage.
image=$(docker inspect doxagent-v2-v2-scheduler-1 --format '{{.Image}}')
exec docker run --rm --name doxagent-nwd-liquidity-batch +  --network doxagent-v2_default --add-host host.docker.internal:host-gateway +  --cpus .5 --memory 512m --pids-limit 64 --cap-drop ALL +  --security-opt no-new-privileges:true --read-only --tmpfs /tmp:rw,nosuid,size=32m +  -v doxagent-v2_v2-data:/data +  "$image" python -B -m doxagent.nwd.liquidity_batch "$@"
