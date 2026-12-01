import os 
import django
from django.core.files.storage import default_storage

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

print("Django storage backend:")
print(default_storage.__class__.__name__)