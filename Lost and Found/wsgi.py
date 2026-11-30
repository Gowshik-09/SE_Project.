"""WSGI entrypoint for Gunicorn (`gunicorn wsgi:app` or `gunicorn app:application`)."""

from app import application

app = application
