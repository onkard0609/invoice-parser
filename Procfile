web: gunicorn web_ui.wsgi:application --bind 0.0.0.0:$PORT
worker: python auto_watcher.py
