"""
Réglages de TEST MANUEL : identiques à project.settings, mais sur une COPIE
locale de la base (scripts/manual_test/test_db.sqlite3). Ne touche ni la base
PostgreSQL distante (.env) ni db.sqlite3.

    python manage.py runserver --settings=scripts.manual_test.settings_test
"""
import os
from pathlib import Path

os.environ['DB_HOST'] = ''  # empêche .env d'activer PostgreSQL (load_dotenv n'écrase pas)

from project.settings import *  # noqa: E402,F401,F403

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': Path(__file__).resolve().with_name('test_db.sqlite3'),
    }
}
