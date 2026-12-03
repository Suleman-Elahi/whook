from fastapi import WebSocket
from typing import Dict, List


class ConnectionManager:
    """Per-user WebSocket connection manager.

    Sockets are registered under the authenticated user's id so events can be
    delivered only to the webhook owner (server-side fan-out).
    """

    def __init__(self):
        self.user_connections: Dict[int, List[WebSocket]] = {}

    @property
    def active_connections(self) -> List[WebSocket]:
        return [ws for conns in self.user_connections.values() for ws in conns]

    async def connect(self, websocket: WebSocket, user_id: int):
        await websocket.accept()
        self.user_connections.setdefault(user_id, []).append(websocket)

    def disconnect(self, websocket: WebSocket, user_id: int | None = None):
        if user_id is not None:
            conns = self.user_connections.get(user_id, [])
            if websocket in conns:
                conns.remove(websocket)
            if not conns:
                self.user_connections.pop(user_id, None)
            return
        for uid, conns in list(self.user_connections.items()):
            if websocket in conns:
                conns.remove(websocket)
                if not conns:
                    self.user_connections.pop(uid, None)

    async def send_to_user(self, user_id: int, message: dict):
        dead = []
        for connection in list(self.user_connections.get(user_id, [])):
            try:
                await connection.send_json(message)
            except Exception:
                dead.append(connection)
        for connection in dead:
            self.disconnect(connection, user_id)

    async def broadcast(self, message: dict):
        """Broadcast to all connected users. Prefer send_to_user for webhook events."""
        for user_id in list(self.user_connections.keys()):
            await self.send_to_user(user_id, message)
