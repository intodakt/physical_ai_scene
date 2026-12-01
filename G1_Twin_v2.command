#!/bin/bash
# Scene Studio v2. Shares the original launcher's Python setup and recording store.
cd "$(dirname "$0")"
exec ./G1_Twin.command --ui v2 --port 8603 "$@"
