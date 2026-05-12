#!/bin/bash
# Chronicle Inbox Processor
# Triggered by systemd.path when a new JSONL lands in ~/chronicle-inbox/
# Runs full ingest + pipeline, moves file to trash on success.

set -euo pipefail

INBOX=~/chronicle-inbox
TRASH=~/chronicle-trash
LOG=~/logs/chronicle-inbox.log
PIPELINE=~/projects/chronicle/pipeline
ENV_FILE=~/chronicle-pipeline.env

TG_TOKEN="8604471291:AAHyrGR83sgxA1qs-8CcgvZoj5LCVPJo2jY"
TG_CHAT="6226044834"

log()    { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG"; }
notify() { curl -s -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage"                -d chat_id="$TG_CHAT" -d text="$1" > /dev/null 2>&1 || true; }

# Source pipeline env
set -a; source "$ENV_FILE"; set +a

# Find unprocessed JSONL files in inbox
FILES=($(ls "$INBOX"/*.jsonl 2>/dev/null || true))
if [ ${#FILES[@]} -eq 0 ]; then
    exit 0
fi

for FILE in "${FILES[@]}"; do
    FILENAME=$(basename "$FILE")
    log "Processing: $FILENAME"

    # Stage 1: Ingest
    if ! python3 "$PIPELINE/ingest_claude_code.py" "$FILE" >> "$LOG" 2>&1; then
        log "ERROR: ingest failed for $FILENAME"
        notify "Chronicle inbox: ingest FAILED for $FILENAME"
        continue
    fi
    log "Ingest complete: $FILENAME"

    # Stage 2: Segment new conversations
    if ! python3 "$PIPELINE/segment_conversations.py" >> "$LOG" 2>&1; then
        log "ERROR: segmentation failed for $FILENAME"
        notify "Chronicle inbox: segmentation FAILED for $FILENAME"
        continue
    fi
    log "Segmentation complete"

    # Stage 3: Abstract + embed new segments
    if ! python3 "$PIPELINE/abstract_and_embed.py" >> "$LOG" 2>&1; then
        log "ERROR: abstract/embed failed for $FILENAME"
        notify "Chronicle inbox: abstract/embed FAILED for $FILENAME"
        continue
    fi
    log "Abstract/embed complete"

    # Stage 4: Identity extraction
    if ! python3 "$PIPELINE/extract_identity.py" >> "$LOG" 2>&1; then
        log "ERROR: identity extraction failed for $FILENAME"
        notify "Chronicle inbox: identity extraction FAILED for $FILENAME"
        continue
    fi
    log "Identity extraction complete"

    # All stages passed — move to trash with timestamp
    TIMESTAMP=$(date '+%Y-%m-%d_%H-%M-%S')
    mv "$FILE" "$TRASH/${TIMESTAMP}_${FILENAME}"
    log "Done: $FILENAME → trash/${TIMESTAMP}_${FILENAME}"
    notify "Chronicle updated from $FILENAME ✓"
done
