#!/bin/sh
set -eu
umask 077
ac_video_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ac_video_root"
exec node --import tsx scripts/e2e-local.ts "$@"
