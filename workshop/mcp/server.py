"""Remote MCP server on the official Python SDK, Streamable HTTP at /mcp (SPEC §7, §8).

Every request needs a Bearer JWT bound to the MCP resource with `skills:read`;
the SDK sends the 401/403 challenges. Tools resolve the token subject to a user
on each call and read through `workshop.mcp.queries`, so grants are rechecked
every time and revocation applies to the next call.
"""

from urllib.parse import urlsplit

from asgiref.sync import sync_to_async
from django.conf import settings
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl, BaseModel

from workshop.oauth.resource import InvalidToken, verify_access_token

from . import queries

REQUIRED_SCOPE = "skills:read"


# Typed results give clients an output schema and structured content.
class SkillMatch(BaseModel):
    name: str
    description: str
    digest: str
    public: bool


class SearchResult(BaseModel):
    total: int
    skills: list[SkillMatch]


class ReferenceEntry(BaseModel):
    path: str
    size: int
    sha256: str


class SkillRevision(BaseModel):
    name: str
    digest: str
    public: bool
    instructions: str
    references: list[ReferenceEntry]


class ReferenceContent(BaseModel):
    name: str
    digest: str
    path: str
    content: str


class WorkshopTokenVerifier:
    """Adapts `workshop.oauth.resource` (shared with REST) to the SDK's TokenVerifier."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await sync_to_async(verify_access_token)(token, settings.MCP_RESOURCE)
        except InvalidToken:
            return None
        return AccessToken(
            token=token,
            client_id=claims.client_id,
            scopes=sorted(claims.scopes),
            resource=claims.audience,
            subject=str(claims.user.pk),
        )


def _allowed_hosts() -> list[str]:
    hosts = {urlsplit(settings.WORKSHOP_ORIGIN).netloc}
    for host in settings.ALLOWED_HOSTS:
        if host and host != "*":
            hosts |= {host.lstrip("."), f"{host.lstrip('.')}:*"}
    return sorted(hosts)


def _allowed_origins() -> list[str]:
    return [settings.WORKSHOP_ORIGIN]


async def _call(function, *args):
    token = get_access_token()
    subject = token.subject if token else None
    try:
        return await sync_to_async(_as_actor)(function, subject, *args)
    except queries.NotFound as exc:
        raise ToolError(str(exc)) from exc


def _as_actor(function, subject, *args):
    return function(queries.actor_for(subject), *args)


def create_server() -> MCPServer:
    server = MCPServer(
        "Skill Workshop",
        instructions=(
            "Search published Agent Skills you can access, pick a revision digest, then read "
            "its SKILL.md instructions and individual reference files."
        ),
        token_verifier=WorkshopTokenVerifier(),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.OAUTH_ISSUER),
            resource_server_url=AnyHttpUrl(settings.MCP_RESOURCE),
            required_scopes=[REQUIRED_SCOPE],
            validate_token_resource=True,
        ),
    )

    @server.tool()
    async def search_skills(query: str = "", limit: int = 20, offset: int = 0) -> SearchResult:
        """Search published skills you can access by name or description."""
        return SearchResult(**await _call(queries.search, query, limit, offset))

    @server.tool()
    async def get_skill(name: str, digest: str | None = None) -> SkillRevision:
        """Get a skill's SKILL.md and reference list. Without `digest`, the latest release."""
        return SkillRevision(**await _call(queries.get_skill, name, digest))

    @server.tool()
    async def read_reference(name: str, digest: str, path: str) -> ReferenceContent:
        """Read one text file of a skill revision, e.g. `references/guide.md`."""
        return ReferenceContent(**await _call(queries.read_reference, name, digest, path))

    return server


def create_app(server: MCPServer | None = None):
    """The SDK's Starlette app for /mcp. Its lifespan runs the session manager."""
    server = server or create_server()
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_allowed_hosts(),
            allowed_origins=_allowed_origins(),
        ),
    )
