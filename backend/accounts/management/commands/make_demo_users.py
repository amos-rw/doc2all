"""Two made-up accounts for trying the app on a developer's computer. Refused outside development."""
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User

PASSWORD = "doc2all-demo-pass"  # made-up, the same as the demo pages (frontend/src/api/mock/state.js)
ACCOUNTS = [("amos@example.com", User.USER), ("admin@example.com", User.ADMIN)]


class Command(BaseCommand):
    help = "Create the made-up accounts amos@example.com and admin@example.com (development only)."

    def handle(self, **options):
        if not settings.DEBUG:
            raise CommandError("Only on a developer's computer.")
        for email, role in ACCOUNTS:
            user, _ = User.objects.get_or_create(email=email, defaults={"password_hash": "!"})
            user.password_hash, user.role, user.email_confirmed_at = make_password(PASSWORD), role, user.email_confirmed_at or timezone.now()
            user.save()
            self.stdout.write(f"{email} ({role}) ready.")
        self.stdout.write("Sign-in codes are printed in the server window.")
