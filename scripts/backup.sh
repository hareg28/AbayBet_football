#!/bin/sh
# Automated daily logical backup of the betting database (blueprint §8).
#
# Produces a timestamped, gzipped pg_dump into $BACKUP_DIR and prunes dumps
# older than $BACKUP_RETENTION_DAYS. Intended to be run once per day by the
# `backup` compose service, but can also be invoked from cron or by hand.
set -eu

: "${DATABASE_URL:?DATABASE_URL is required}"
: "${BACKUP_DIR:=/backups}"
: "${BACKUP_RETENTION_DAYS:=7}"

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FILE="$BACKUP_DIR/betting-$STAMP.sql.gz"

echo "[backup] $(date -u) dumping to $FILE"
pg_dump --no-owner --no-privileges --clean --if-exists "$DATABASE_URL" | gzip > "$FILE"

echo "[backup] pruning dumps older than ${BACKUP_RETENTION_DAYS} day(s)"
find "$BACKUP_DIR" -name 'betting-*.sql.gz' -type f -mtime "+${BACKUP_RETENTION_DAYS}" -delete

echo "[backup] done"
