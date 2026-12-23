"""POST /api/eval/token: the competition's evaluation-token endpoint.

Public by design (no API key, no authentication): the hidden evaluator must be able to call it freely.
Every successful call creates a brand-new passwordless user, so evaluation runs never share carts or orders.
Abuse risk and the deployment-level mitigation are documented in ARCHITECTURE.md.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.tokens import create_access_token
from app.config import get_eval_token_expire_minutes
from app.database import get_db
from app.schemas.eval import EvalTokenRequest, EvalTokenResponse
from app.services import user_service

router = APIRouter(prefix="/api/eval", tags=["evaluation"])


@router.post("/token", response_model=EvalTokenResponse)
def create_eval_token(body: EvalTokenRequest, db: Session = Depends(get_db)) -> EvalTokenResponse:
    user = user_service.create_eval_user(db, body)
    token = create_access_token(user.id, timedelta(minutes=get_eval_token_expire_minutes()))
    return EvalTokenResponse(token=token)
