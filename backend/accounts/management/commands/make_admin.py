"""Gives the administrator role. Only this command can: no call from the browser can (SR-06)."""
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from core import audit


class Command(BaseCommand):
    help = "Give the administrator role to an account (or take it away with --remove)."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--remove", action="store_true")

    def handle(self, email, remove, **options):
        user = User.objects.filter(email=email.strip().lower(), email_confirmed_at__isnull=False).first()
        if user is None:
            raise CommandError("No confirmed account has that email.")
        user.role = User.USER if remove else User.ADMIN
        user.save(update_fields=["role"])
        audit.record("Role removed" if remove else "Role given", target=user.id)
        self.stdout.write(f"{user.id} is now {user.role}.")
