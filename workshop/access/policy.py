"""Single entry point for visibility and permission decisions (SPEC §6, §7).

Every adapter resolves objects through `visible_skills()` and checks actions
with `can()`. Invisible resources must surface as 404 and forbidden actions on
visible resources as 403; adapters map `NotVisible` and `Forbidden` accordingly.

M2 temporary policy: any authenticated user may see and do everything; anonymous
users see nothing. M3 replaces this with workspace and skill role grants.
"""

from enum import StrEnum

from django.db.models import QuerySet

from workshop.skills.models import Skill


class Action(StrEnum):
    READ = "read"
    IMPORT = "import"
    FREEZE = "freeze"
    PUBLISH = "publish"
    CREATE_SKILL = "create_skill"


class NotVisible(LookupError):
    """The resource does not exist for this caller (maps to 404)."""


class Forbidden(PermissionError):
    """The resource is visible but the action is not allowed (maps to 403)."""


def _authenticated(actor) -> bool:
    return bool(actor is not None and actor.is_authenticated and actor.is_active)


def visible_skills(actor) -> QuerySet[Skill]:
    if not _authenticated(actor):
        return Skill.objects.none()
    return Skill.objects.all()


def get_visible_skill(actor, name: str) -> Skill:
    try:
        return visible_skills(actor).get(name=name)
    except Skill.DoesNotExist as exc:
        raise NotVisible(name) from exc


def can(actor, action: Action, obj=None) -> bool:
    return _authenticated(actor)


def require(actor, action: Action, obj=None) -> None:
    if not can(actor, action, obj):
        raise Forbidden(action)
