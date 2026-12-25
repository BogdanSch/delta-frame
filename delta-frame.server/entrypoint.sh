#!/bin/sh
set -e

python manage.py migrate --noinput

if [ -n "${DJANGO_SUPERUSER_USERNAME:-}" ] \
   && [ -n "${DJANGO_SUPERUSER_EMAIL:-}" ] \
   && [ -n "${DJANGO_SUPERUSER_PASSWORD:-}" ]; then
  python manage.py shell << 'EOF'
import os
from django.contrib.auth import get_user_model

User = get_user_model()
username = os.environ["DJANGO_SUPERUSER_USERNAME"]
email = os.environ["DJANGO_SUPERUSER_EMAIL"]
password = os.environ["DJANGO_SUPERUSER_PASSWORD"]

user = User.objects.filter(username=username).first()
if user is None:
    user = User.objects.create_superuser(
        username=username,
        email=email,
        password=password,
    )
    user.role = "ADMIN"
    user.save(update_fields=["role"])
    print(f"Superuser '{username}' created with role='ADMIN'.")
elif not user.is_superuser or not user.is_staff or user.role != "ADMIN":
    user.is_superuser = True
    user.is_staff = True
    user.role = "ADMIN"
    user.save(update_fields=["is_superuser", "is_staff", "role"])
    print(f"Superuser '{username}' updated to role='ADMIN'.")
else:
    print(f"Superuser '{username}' already exists.")
EOF
fi

case "${RUN_SEED:-true}" in
  true|True|TRUE|1|yes|Yes|YES)
    python manage.py seed
    ;;
esac

exec "$@"