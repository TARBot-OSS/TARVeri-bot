#!/usr/bin/env bash
# Deduplicated, encrypted long-term SQLite snapshots with BorgBackup.
# Complements Litestream (continuous ~10s RPO replication) with daily/weekly/monthly history.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

usage() {
  cat <<'EOF'
Usage: scripts/borg_backup.sh [backup|--init|--list|--check|--help]

  backup (default)  VACUUM INTO a consistent snapshot, verify it, borg create, prune, compact
  --init            borg init --encryption=repokey-blake2 "$TARVERI_BORG_REPO"
  --list            borg list "$TARVERI_BORG_REPO"
  --check           borg check "$TARVERI_BORG_REPO"
  -h, --help        show this help

Config (from the environment or .env / $TARVERI_ENV_FILE):
  TARVERI_BORG_REPO            required, e.g. /srv/borg/tarveri or ssh://user@host/./tarveri
  BORG_PASSPHRASE              repository passphrase (read by borg itself)
  TARVERI_DB_PATH              default tarveri.db
  TARVERI_BORG_COMPRESSION     default zstd,6
  TARVERI_BORG_CHUNKER_PARAMS  default buzhash,10,16,12,4095 (small chunks match 4 KB SQLite pages)
  TARVERI_BORG_KEEP_DAILY      default 14
  TARVERI_BORG_KEEP_WEEKLY     default 8
  TARVERI_BORG_KEEP_MONTHLY    default 12
  TARVERI_BORG_INCLUDE_LOGS    default false; true also archives TARVERI_LOGS_DIR (default logs)
EOF
}

# Parse KEY=VALUE lines only; never executes the file. Real environment variables win.
load_env() {
  local env_file="${TARVERI_ENV_FILE:-$REPO_ROOT/.env}"
  [[ -f "$env_file" ]] || return 0
  local line key value
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    line="${line#export }"
    [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    value="${value%"${value##*[![:space:]]}"}"
    if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then
      value="${BASH_REMATCH[1]}"
    fi
    [[ -n "${!key+x}" ]] || export "$key=$value"
  done <"$env_file"
}

die() {
  echo "borg_backup: $*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "'$1' is not installed"
}

require_repo() {
  [[ -n "${TARVERI_BORG_REPO:-}" ]] || die "TARVERI_BORG_REPO is not set (see scripts/borg_backup.sh --help)"
  # borg create runs from the staging dir, so pin a relative local path to the repo root.
  [[ "$TARVERI_BORG_REPO" == /* || "$TARVERI_BORG_REPO" == *:* ]] || TARVERI_BORG_REPO="$REPO_ROOT/$TARVERI_BORG_REPO"
}

run_backup() {
  require_cmd sqlite3
  require_cmd borg
  require_repo
  local db_path="${TARVERI_DB_PATH:-tarveri.db}"
  [[ -f "$db_path" ]] || die "database not found: $db_path"

  local compression="${TARVERI_BORG_COMPRESSION:-zstd,6}"
  # borg 1.4 needs ALGO,MIN_EXP,MAX_EXP,MASK_BITS,WINDOW_SIZE; a four-value form gets the default window appended.
  local chunker="${TARVERI_BORG_CHUNKER_PARAMS:-buzhash,10,16,12,4095}"
  [[ "$chunker" == buzhash,*,*,* && "$chunker" != buzhash,*,*,*,* ]] && chunker="$chunker,4095"

  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  chmod 700 "$TMP_DIR"
  local snap="$TMP_DIR/tarveri.db"

  # Consistent, uncompressed copy: borg deduplicates raw pages far better than a pre-gzipped file.
  sqlite3 "$db_path" "VACUUM INTO '$snap';"
  local check
  check="$(sqlite3 "$snap" "PRAGMA quick_check;")"
  [[ "$check" == "ok" ]] || die "snapshot failed quick_check: $check"

  local -a paths=("tarveri.db")
  if [[ "${TARVERI_BORG_INCLUDE_LOGS:-false}" == "true" ]]; then
    local logs_dir="${TARVERI_LOGS_DIR:-logs}"
    [[ -d "$logs_dir" ]] && paths+=("$(cd "$logs_dir" && pwd)")
  fi

  # Archive from inside the staging dir so paths are stable across runs (better dedup, simple restore).
  (cd "$TMP_DIR" && borg create --stats --compression "$compression" --chunker-params "$chunker" \
    "$TARVERI_BORG_REPO::tarveri-{now:%Y-%m-%d_%H-%M-%S}" "${paths[@]}")

  borg prune --list --glob-archives 'tarveri-*' \
    --keep-daily="${TARVERI_BORG_KEEP_DAILY:-14}" \
    --keep-weekly="${TARVERI_BORG_KEEP_WEEKLY:-8}" \
    --keep-monthly="${TARVERI_BORG_KEEP_MONTHLY:-12}" \
    "$TARVERI_BORG_REPO"
  borg compact "$TARVERI_BORG_REPO"
}

case "${1:-backup}" in
  -h | --help)
    usage
    ;;
  --init)
    load_env
    require_cmd borg
    require_repo
    borg init --encryption=repokey-blake2 "$TARVERI_BORG_REPO"
    ;;
  --list)
    load_env
    require_cmd borg
    require_repo
    borg list "$TARVERI_BORG_REPO"
    ;;
  --check)
    load_env
    require_cmd borg
    require_repo
    borg check "$TARVERI_BORG_REPO"
    ;;
  backup)
    load_env
    run_backup
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
