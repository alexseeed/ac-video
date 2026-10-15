#!/bin/zsh
set -euo pipefail
umask 077
ac_video_env="${AC_VIDEO_WORKER_ENV:-$HOME/.config/ac-video/worker.env}"
[[ -f "$ac_video_env" && ! -L "$ac_video_env" ]] || { print -u2 'Worker configuration is missing or a symlink'; exit 1; }
[[ "$(/usr/bin/stat -f '%Lp' "$ac_video_env")" == 600 && "$(/usr/bin/stat -f '%u' "$ac_video_env")" == "$(id -u)" ]] || { print -u2 'Worker configuration must be owned by the current user with chmod 600'; exit 1; }
set -a
source "$ac_video_env"
set +a
: "${DATA_DIR:?Missing DATA_DIR}" "${NODE_BIN_DIR:?Missing NODE_BIN_DIR}" "${WORKER_APP_DIR:?Missing WORKER_APP_DIR}"
export PATH="$NODE_BIN_DIR:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$WORKER_APP_DIR"
DATA_DIR="$("$NODE_BIN_DIR/node" --import tsx --input-type=module -e 'import { ensureDataDirectory } from "./src/model.ts"; process.stdout.write(ensureDataDirectory(process.env.DATA_DIR));')"
export DATA_DIR
mkdir -p "$DATA_DIR/logs"
exec /usr/bin/caffeinate -i "$NODE_BIN_DIR/node" --import tsx src/cli.ts worker run >>"$DATA_DIR/logs/worker.log" 2>>"$DATA_DIR/logs/worker-error.log"
