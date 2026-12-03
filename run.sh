#!/bin/bash
# Local-dev convenience only: runs the API server AND the RQ worker in one
# container. This is intentionally NOT the production shape (see
# docker-compose.yml, which runs separate `app` and `worker` services so PID 1,
# signals, restarts, and scaling behave correctly).
set -euo pipefail

cleanup() {
    echo "Stopping services..."
    kill $WORKER_PID $SERVER_PID 2>/dev/null
    wait $WORKER_PID $SERVER_PID 2>/dev/null
    exit 0
}

trap cleanup SIGINT SIGTERM

# Initialize database tables
echo "Initializing database..."
uv run python init_db.py

uv run python worker.py &
WORKER_PID=$!

uv run uvicorn main:app --host 0.0.0.0 --port 5000 &
SERVER_PID=$!

echo "Worker PID: $WORKER_PID, Server PID: $SERVER_PID"
echo "Press Ctrl+C to stop"

wait
