from fastapi import Request, HTTPException
from typing import Optional
from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError
from app.models import User
from app.core import SessionLocal


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_current_user(request: Request) -> Optional[dict]:
    """Get current user from session"""
    return request.session.get('user')


def require_auth(request: Request) -> dict:
    """Require authentication, raise exception if not authenticated"""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


async def get_or_create_user(email: str, name: str, picture: str, google_id: str) -> dict:
    """Get existing user or create new one, returns user data dict"""
    if not email or not google_id:
        raise ValueError("email and google_id are required")
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.google_id == google_id).first()

        if not user:
            # Another account may already use this email (e.g. re-created Google id).
            # Attach to it rather than crashing on the unique constraint.
            user = db.query(User).filter(User.email == email).first()
            if user:
                user.google_id = google_id
            else:
                user = User(
                    email=email,
                    name=name,
                    picture=picture,
                    google_id=google_id,
                    created_at=_utcnow_naive(),
                    last_login=_utcnow_naive()
                )
                db.add(user)
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    user = db.query(User).filter(User.google_id == google_id).first()
                    if not user:
                        raise
                else:
                    db.refresh(user)
        if user.id is not None and (user.last_login is None or True):
            # Update last login
            user.last_login = _utcnow_naive()
            if name:
                user.name = name
            if picture:
                user.picture = picture
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                db.refresh(user)
            else:
                db.refresh(user)

        # Return a dict instead of the ORM object
        return {
            'id': user.id,
            'email': user.email,
            'name': user.name,
            'picture': user.picture,
            'google_id': user.google_id
        }
    finally:
        db.close()
