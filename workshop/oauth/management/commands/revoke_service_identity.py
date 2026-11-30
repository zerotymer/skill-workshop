"""Revoke a service identity (SPEC §10 BL-04: agent adapters use revocable identities).

Deactivates the user, deletes its OAuth clients and every token they issued. Its
past observations and audit records stay; nothing it sends is accepted afterwards.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from oauth2_provider.models import get_access_token_model, get_application_model

from workshop.accounts.models import ServiceIdentity


class Command(BaseCommand):
    help = "Deactivate a service identity and delete its clients and tokens."

    def add_arguments(self, parser):
        parser.add_argument("username")

    @transaction.atomic
    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"]).first()
        if user is None or not ServiceIdentity.objects.filter(user=user).exists():
            raise CommandError(f"{options['username']!r} is not a service identity")
        tokens = get_access_token_model().objects.filter(user=user)
        token_count = tokens.count()
        tokens.delete()
        clients, _ = get_application_model().objects.filter(user=user).delete()
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.stdout.write(
            f"revoked {user.get_username()}: {token_count} token(s), clients deleted ({clients})"
        )
