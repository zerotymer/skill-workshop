"""Create a CI/import service identity with a client-credentials OAuth client (SPEC §6, §8).

The identity gets one content role (Author by default) at skill or workspace scope.
It can never approve, publish or administer access, and its client can never
request reviews:approve or releases:publish. The client secret is printed once.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from oauth2_provider.generators import generate_client_secret
from oauth2_provider.models import get_application_model

from workshop.access import services as access
from workshop.access.models import Role
from workshop.accounts.models import ServiceIdentity, Workspace

SERVICE_ROLES = (Role.READER, Role.AUTHOR)


class Command(BaseCommand):
    help = "Create a service identity, its role grant and a client-credentials client."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--workspace", required=True, help="workspace slug")
        parser.add_argument("--skill", help="limit the grant to this skill")
        parser.add_argument("--role", default=Role.AUTHOR, choices=SERVICE_ROLES)
        parser.add_argument("--granted-by", required=True, help="an Owner of the workspace")
        parser.add_argument("--description", default="")

    @transaction.atomic
    def handle(self, *args, **options):
        users = get_user_model().objects
        try:
            owner = users.get(username=options["granted_by"], is_active=True)
            workspace = Workspace.objects.get(slug=options["workspace"])
        except (users.model.DoesNotExist, Workspace.DoesNotExist) as exc:
            raise CommandError(str(exc)) from exc
        skill = access.workspace_skill(workspace, options["skill"]) if options["skill"] else None

        if users.filter(username=options["username"]).exists():
            raise CommandError(f"user {options['username']!r} already exists")
        user = users.create_user(options["username"])  # unusable password: no web login
        ServiceIdentity.objects.create(user=user, description=options["description"])
        access.grant_role(owner, workspace, options["role"], user=user, skill=skill)

        secret = generate_client_secret()
        application = get_application_model().objects.create(
            name=f"service:{user.username}",
            user=user,
            client_type="confidential",
            authorization_grant_type="client-credentials",
            client_secret=secret,
        )
        self.stdout.write(f"client_id={application.client_id}")
        self.stdout.write(f"client_secret={secret}")
        self.stdout.write("Store the secret now; it is hashed and cannot be shown again.")
