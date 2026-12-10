"""Run this once to connect Rose to your Google account.

It opens your browser so you can approve access, then saves token.json
next to this file. Keep credentials.json and token.json private.
"""
import os
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

import google_tools as gt
import briefing_google

creds_file = os.path.join(gt.HERE, "credentials.json")
if not os.path.exists(creds_file):
    sys.exit("credentials.json not found. Download it from Google Cloud and put it in this folder.")

if sys.argv[1:]:
    if sys.argv[1:] != ["--briefing-readonly"]:
        sys.exit("Usage: connect_google.py [--briefing-readonly]")
    flow = InstalledAppFlow.from_client_secrets_file(
        creds_file, list(briefing_google.READ_ONLY_SCOPES))
    creds = flow.run_local_server(port=0)
    briefing_google.save_credentials(creds)
    print("Saved briefing_token.json with read-only scopes:")
    print("\n".join(briefing_google.READ_ONLY_SCOPES))
    sys.exit(0)

flow = InstalledAppFlow.from_client_secrets_file(creds_file, gt.SCOPES)
creds = flow.run_local_server(port=0)
with open(gt.TOKEN, "w") as f:
    f.write(creds.to_json())
print("Connected! You can close the browser tab. Restart Rose to use email and calendar.")