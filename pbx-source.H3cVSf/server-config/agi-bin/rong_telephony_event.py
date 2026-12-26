#!/usr/bin/env python3
import sys
import json
import time
import hmac
import hashlib
import urllib.request
from datetime import datetime, timezone

# ---------------- CONFIGURATION ----------------
PROJECT_URL = "https://your-project-domain.com/api/telephony/pbx/events"
PBX_TOKEN = "9f8b2c14e7a3d82054bc91203487f6e1a5d2c8e4b7a1f30965d8c2e4a1b7f903"
# -----------------------------------------------

def send_event(event_type, linked_id, leg_id, direction, caller, destination, extension, reason=None, recording=None):
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    event_id = f"evt_{linked_id}_{event_type}_{int(time.time())}"

    payload = {
        "event_id": event_id,
        "linked_id": str(linked_id),
        "leg_id": str(leg_id) if leg_id else None,
        "type": event_type,              # 'start', 'answer', 'end'
        "occurred_at": now_iso,
        "direction": direction,          # 'incoming' or 'outgoing'
        "caller": str(caller),
        "destination": str(destination),
        "extension": str(extension) if extension else None,
        "reason": reason if reason else "NORMAL_CLEARING",
        "recording": recording if recording else None
    }

    body = json.dumps(payload).encode("utf-8")
    timestamp = str(int(time.time()))

    # Laravel AuthenticatePbx middleware-এর জন্য HMAC-SHA256 সিগনেচার তৈরি:
    sign_payload = f"{timestamp}.".encode("utf-8") + body
    signature = hmac.new(PBX_TOKEN.encode("utf-8"), sign_payload, hashlib.sha256).hexdigest()

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-PBX-Timestamp": timestamp,
        "X-PBX-Signature": signature
    }

    try:
        req = urllib.request.Request(PROJECT_URL, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.read()
    except Exception as e:
        sys.stderr.write(f"Telephony event post error: {str(e)}\n")

if __name__ == "__main__":
    # Command-line arguments: event_type linked_id leg_id direction caller destination extension reason recording
    args = sys.argv[1:]
    if len(args) >= 6:
        send_event(
            event_type=args[0],
            linked_id=args[1],
            leg_id=args[2],
            direction=args[3],
            caller=args[4],
            destination=args[5],
            extension=args[6] if len(args) > 6 else None,
            reason=args[7] if len(args) > 7 else None,
            recording=args[8] if len(args) > 8 else None
        )
