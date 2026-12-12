"""WSGI entrypoint for production servers (gunicorn on Render/Linux, waitress on Windows)."""

from zoutube.web import create_app

app = create_app()
