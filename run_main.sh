#!/bin/bash

LOCKFILE="/root/data_entry/main.lock"
PYTHON="/usr/bin/python3"
SCRIPT="/root/data_entry/main.py"
LOGFILE="/root/data_entry/cron_run.log"

# If lock file exists, do not run
if [ -f "$LOCKFILE" ]; then
    echo "$(date) - Script already running, skipping" >> "$LOGFILE"
    exit 0
fi

# Create lock
touch "$LOCKFILE"

echo "$(date) - Starting main.py" >> "$LOGFILE"

# Run your Python script
$PYTHON $SCRIPT >> "$LOGFILE" 2>&1

echo "$(date) - Completed main.py" >> "$LOGFILE"

# Remove lock
rm -f "$LOCKFILE"
