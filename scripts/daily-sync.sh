#!/bin/bash
set -euo pipefail
umask 077
exec "$HOME/.local/bin/agent-memory" sync
