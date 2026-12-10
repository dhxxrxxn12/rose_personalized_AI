"""Small terminal client for the same Gemini-only Rose server as the web UI."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ENDPOINT = os.getenv("ROSE_URL", "http://127.0.0.1:8765/chat")

print("Rose online. Type 'exit' to quit.\n")
while True:
    user_input = input("You: ").strip()
    if not user_input:
        continue
    if user_input.lower() in ("exit", "quit"):
        print("Rose: Bye!\n")
        break
    req = Request(ENDPOINT, data=json.dumps({"message": user_input}).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=180) as response:
            payload = json.loads(response.read().decode())
        print(f"\nRose: {payload.get('reply', 'No reply returned.')}\n")
    except HTTPError as e:
        print(f"[Rose server returned HTTP {e.code}]\n")
    except URLError:
        print("[Rose is offline. Start her with start_rose.sh.]\n")
