import uuid
from datetime import datetime, timedelta, timezone

import jwt


class LiveKitRoom:
    def __init__(self, config: dict):
        self.api_key = config.get("livekit_api_key", "")
        self.secret = config.get("livekit_secret", "")
        self.url = config.get("livekit_url", "ws://localhost:7880")

    def connect(self, identity: str, room: str) -> dict:
        if not (self.api_key and self.secret and self.url):
            raise RuntimeError(
                "Configure the LiveKit URL, API key, and signing secret before joining a room."
            )
        now = datetime.now(tz=timezone.utc)
        payload = {
            "iss": self.api_key,
            "sub": identity,
            "aud": "livekit",
            "iat": now,
            "exp": now + timedelta(hours=1),
            "nbf": now,
            "jti": str(uuid.uuid4()),
            "video": {
                "room": room,
                "roomJoin": True,
                "canPublish": True,
                "canSubscribe": True,
            },
        }
        return {
            "provider": "livekit",
            "protocol": "livekit",
            "url": self.url,
            "token": jwt.encode(payload, self.secret, algorithm="HS256"),
            "transport": "livekit",
        }
