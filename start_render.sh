#!/usr/bin/env bash
set -e

python auto_watcher.py &
exec gunicorn web_ui.wsgi:application --bind 0.0.0.0:$PORT --timeout 120 --workers 1
