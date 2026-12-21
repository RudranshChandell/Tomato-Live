"""AI support endpoint grounded in real order/location/delay tools."""

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis
from app.core.security import AuthenticatedUser, get_current_user
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.order_service import authorize_order_access
from app.services.support_service import answer_support_question

router = APIRouter(prefix="/api/support", tags=["support"])


@router.post("/ask", response_model=SupportAskResponse)
async def ask_support(
    payload: SupportAskRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> SupportAskResponse:
    """Answer customer order questions using live DB/Redis tool calls with LLM fallback."""
    order = await authorize_order_access(db=db, order_id=payload.order_id, actor=current_user)
    return await answer_support_question(
        db=db,
        redis_client=redis_client,
        order=order,
        question=payload.question,
    )
