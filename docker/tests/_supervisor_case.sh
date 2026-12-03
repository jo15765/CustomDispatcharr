#!/bin/bash
set -uo pipefail
. "$1"
export LOG_COLLECTOR_RESTART_DELAY=0

case "$2" in
    always-fails)
        start_log_collector() { return 1; }
        printf 'a line the collector never saw\n' \
            | supervise_log_collector user python /tmp 2>&1
        ;;
    slow-failures)
        ATTEMPT=0
        start_log_collector() {
            ATTEMPT=$((ATTEMPT + 1))
            SECONDS=$((SECONDS + 3600))
            [ "$ATTEMPT" -gt 5 ]
        }
        supervise_log_collector user python /tmp 2>&1 < /dev/null
        echo "attempts=$ATTEMPT"
        ;;
esac
