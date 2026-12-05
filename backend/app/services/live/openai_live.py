"""Negotiate the GPT-Live browser connection with the project key on Float."""

import requests

LIVE_SESSION_URL = "https://api.openai.com/v1/live/sessions"
LIVE_MODEL = "gpt-live-1.1"


class OpenAILive:
    def __init__(self, api_key: str):
        self.api_key = api_key

    def describe(self) -> dict:
        if not self.api_key:
            raise RuntimeError(
                "Configure an OpenAI project key before starting GPT-Live."
            )
        return {
            "provider": "openai-live",
            "protocol": "openai-live",
            "transport": "webrtc",
            "mode": "api",
            "response_model": LIVE_MODEL,
            "voice": "marin",
        }

    def exchange_offer(self, sdp: str, *, instructions: str | None) -> dict:
        self.describe()
        # WebRTC starts inference through this exchange. Retrying can create a second session.
        session = {
            "model": LIVE_MODEL,
            "store": False,
            "delegation": {"type": "client"},
            "instructions": "\n\n".join(
                filter(
                    None,
                    [
                        str(instructions or "").strip(),
                        "When the user asks which tools Float has or what tools are available, "
                        "issue a client delegation immediately. Wait for Float's directory "
                        "result before answering and read only the returned names. "
                        "An empty or unavailable directory must be confirmed by Float. "
                        "For other tool actions, direct the user to text Chat.",
                    ],
                )
            ),
            "client": {
                "data_channel": {
                    "allowed_client_events": [
                        "session.close",
                        "session.commentary.append",
                    ]
                }
            },
        }
        try:
            response = requests.post(
                LIVE_SESSION_URL,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"session": session, "transport": {"type": "webrtc", "sdp": sdp}},
                timeout=(5, 20),
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise RuntimeError(
                "Could not reach the OpenAI GPT-Live session endpoint."
            ) from exc
        if response.status_code != 201:
            raise RuntimeError(
                f"OpenAI rejected the GPT-Live session (HTTP {response.status_code}). "
                "Check your project key and access to GPT-Live."
            )
        try:
            body = response.json()
            answer = body["transport"]["sdp"]
            session_id = body["session"]["id"]
            if (
                body["transport"].get("type") != "webrtc"
                or not isinstance(answer, str)
                or not answer.strip()
                or not isinstance(session_id, str)
                or not session_id.strip()
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise RuntimeError(
                "OpenAI returned an incomplete GPT-Live session answer."
            ) from exc
        return {"sdp": answer, "session_id": session_id}
