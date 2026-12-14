"""Owner-only transport API foundation. No provider data is exposed yet."""
import json
import os

PREFIX = "/v1/transport/"
CAPABILITIES = PREFIX + "capabilities"

def handle(handler, parsed, *, enabled, trusted_tunnel, credentials, authorised):
    if not parsed.path.startswith(PREFIX):
        return False
    if not enabled:
        handler.send_error(404)
        return True
    # The existing local cloudflared trust boundary requires explicit owner
    # verification for this new namespace as well. No trust in client headers
    # alone when operating in tunnel mode.
    allowed = (
        trusted_tunnel and os.environ.get("AHEAD_TRANSPORT_OWNER_ACCESS_VERIFIED") == "1"
        or not trusted_tunnel and bool(credentials) and authorised(handler.headers, credentials)
    )
    if not allowed:
        handler.send_error(403)
        return True
    if parsed.scheme or parsed.netloc or parsed.fragment or parsed.query:
        handler.send_error(400)
        return True
    if parsed.path != CAPABILITIES:
        handler.send_error(404)
        return True
    doc = {
        "schema_version": 1,
        "private": True,
        "providers": {
            name: {"available": False, "status": "not_implemented"}
            for name in ("darwin", "bods", "network_rail")
        }
    }
    handler.reply(json.dumps(doc, separators=(",", ":")).encode("utf-8"))
    return True
