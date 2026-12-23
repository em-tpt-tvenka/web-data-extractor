from fastapi import APIRouter

from app.platforms import registry
from app.platforms.google_news.providers.registry import available_providers
from app.schemas.config_schema import PlatformConfigSchema

router = APIRouter(prefix="/platforms", tags=["platforms"])

@router.get("")
async def list_platforms() -> dict[str, list[str]]:
    return {"platforms": registry.supported_platforms()}

@router.get("/{platform}/config-schema", response_model=PlatformConfigSchema)
async def get_platform_config_schema(platform: str) -> PlatformConfigSchema:
    return registry.get_adapter(platform).config_schema()

@router.get("/google_news/providers")
async def list_news_providers() -> list[dict]:
    """Live availability of every News Intelligence provider -- Google News
    and GDELT are always available (neither needs credentials);
    NewsAPI/Publisher RSS report themselves unavailable with the reason
    until an operator configures them, never silently."""
    return [
        {"name": s.name, "available": s.available, "reason": s.reason, "mode": s.mode}
        for s in available_providers()
    ]
