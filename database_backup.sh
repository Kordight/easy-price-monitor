#!/bin/bash
set -Eeuo pipefail

# Configuration
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${PROJECT_DIR:-$SCRIPT_DIR}"
CONFIG_JSON="$PROJECT_DIR/mysql_config.json"
BACKUP_DIR="${BACKUP_DIR:-$PROJECT_DIR/backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"

# Check if config exists
if [ ! -f "$CONFIG_JSON" ]; then
    echo "Config file $CONFIG_JSON not found!" >&2
    exit 1
fi

# Check dependencies
command -v jq >/dev/null 2>&1 || { echo "jq not found. Install it first." >&2; exit 1; }
command -v mysqldump >/dev/null 2>&1 || { echo "mysqldump not found. Install it first." >&2; exit 1; }
command -v gzip >/dev/null 2>&1 || { echo "gzip not found. Install it first." >&2; exit 1; }

# Read configuration from JSON file
read_config() {
    DB_HOST=$(jq -r '.connection.host // "localhost"' "$CONFIG_JSON")
    DB_USER=$(jq -r '.connection.user' "$CONFIG_JSON")
    DB_PASSWORD=$(jq -r '.connection.password // ""' "$CONFIG_JSON")
    DB_NAME=$(jq -r '.connection.database' "$CONFIG_JSON")
    DB_PORT=$(jq -r '.connection.port // 3306' "$CONFIG_JSON")
}

# Create consistent, compressed InnoDB backup without leaking password in ps aux
create_backup() {
    TIMESTAMP=$(date -u +"%Y%m%d_%H%M%SZ")
    BACKUP_FILE="$BACKUP_DIR/${DB_NAME}_backup_${TIMESTAMP}.sql.gz"
    mkdir -p "$BACKUP_DIR"

    if MYSQL_PWD="$DB_PASSWORD" mysqldump \
        -h "$DB_HOST" \
        -P "$DB_PORT" \
        -u "$DB_USER" \
        --single-transaction \
        --quick \
        --routines \
        --triggers \
        --no-tablespaces \
        --default-character-set=utf8mb4 \
        "$DB_NAME" | gzip -9 > "$BACKUP_FILE"; then
        echo "Backup successful: $BACKUP_FILE"
    else
        rm -f "$BACKUP_FILE"
        echo "Backup failed!" >&2
        exit 1
    fi

    # Prune old backups beyond KEEP_DAYS
    if [ "$KEEP_DAYS" -gt 0 ] 2>/dev/null; then
        find "$BACKUP_DIR" -type f \( -name "${DB_NAME}_backup_*.sql.gz" -o -name "${DB_NAME}_backup_*.sql" \) -mtime +"$KEEP_DAYS" -delete
    fi
}

read_config
create_backup
