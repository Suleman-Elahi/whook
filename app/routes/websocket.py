from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from app.utils.websocket import ConnectionManager
import asyncio
import json
from app.core import get_pubsub

router = APIRouter()
manager = ConnectionManager()


async def redis_listener():
    """Listen for Redis pub/sub messages and deliver to the owning user only."""
    pubsub = get_pubsub()
    print("Redis listener started, subscribed to webhook_events")

    while True:
        try:
            message = pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message and message['type'] == 'message':
                try:
                    data = json.loads(message['data'])
                except (json.JSONDecodeError, TypeError):
                    data = None
                if isinstance(data, dict) and data.get('type') == 'new_webhook_request':
                    user_id = data.get('user_id')
                    try:
                        user_id = int(user_id)
                    except (TypeError, ValueError):
                        user_id = None
                    # Drop ownerless events rather than broadcasting them to everyone.
                    if user_id is not None:
                        await manager.send_to_user(user_id, data)
            else:
                # Block instead of busy-polling: get_message with a timeout above
                # already waits; this keeps idle CPU near zero.
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"Error in redis_listener: {e}")
            await asyncio.sleep(1.0)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # No session access on raw websockets in some setups: accept, then require
    # the client to prove login via the session cookie check below using the
    # same secret. Starlette exposes websocket.session when SessionMiddleware
    # is installed, which it is.
    session = websocket.session if hasattr(websocket, "session") else {}
    user = (session or {}).get("user")
    if not user or not user.get("id"):
        await websocket.close(code=4401)
        return
    try:
        user_id = int(user["id"])
    except (TypeError, ValueError):
        await websocket.close(code=4401)
        return
    await manager.connect(websocket, user_id)
    try:
        while True:
            # Clients send nothing; keep the read so disconnects are detected.
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket, user_id)
    except Exception:
        manager.disconnect(websocket, user_id)
