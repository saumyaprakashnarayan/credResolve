"""
wsgi.py — Production WSGI Entrypoint

WHAT:  Instantiates the Flask application object `app` for Gunicorn or other
       WSGI servers (`gunicorn -w 1 --threads 4 wsgi:app`).
WHY:   Separating module-level WSGI instantiation from `if __name__ == '__main__'`
       prevents Flask's development server from running in production.
"""

from app import create_app

app = create_app()
