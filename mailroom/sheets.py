"""Google Sheets access — strictly read-only.

Scope is spreadsheets.readonly, so the minted token cannot write to the
spreadsheet now or later, regardless of what future code asks for. Only
spreadsheets.get and spreadsheets.values.batchGet are ever called.

The token lives in token_sheets.json, separate from the Gmail tokens: mixing
scopes would force a re-consent of the mail accounts for no reason.
"""

import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from .config import ROOT

SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
CREDENTIALS_FILE = os.path.join(ROOT, "credentials.json")
TOKEN_FILE = os.path.join(ROOT, "token_sheets.json")


def service(interactive=True):
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not interactive:
                raise RuntimeError("no valid Sheets token and --no-auth was set")
            print("\n  Authorising Google Sheets (read-only) — a browser window "
                  "will open.\n  Sign in as the account that owns the CRM sheet.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
        os.chmod(TOKEN_FILE, 0o600)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def inventory(svc, spreadsheet_id):
    """Tab list with declared grid sizes. No cell values."""
    meta = svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id, includeGridData=False).execute()
    tabs = []
    for sheet in meta.get("sheets", []):
        props = sheet["properties"]
        grid = props.get("gridProperties", {})
        tabs.append({
            "title": props["title"],
            "sheet_id": props["sheetId"],
            "index": props.get("index"),
            "declared_rows": grid.get("rowCount"),
            "declared_cols": grid.get("columnCount"),
            "hidden": props.get("hidden", False),
        })
    return meta.get("properties", {}).get("title", ""), tabs


def read_tab(svc, spreadsheet_id, title):
    """Every populated cell of one tab, as a list of row-lists of strings.

    FORMATTED_VALUE returns what is displayed in the sheet, which is what a
    hand-maintained notes document actually means. Trailing empty cells are
    not padded by the API, so rows are ragged by design — preserved as-is.
    """
    resp = svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"'{title}'",
        majorDimension="ROWS",
        valueRenderOption="FORMATTED_VALUE",
        dateTimeRenderOption="FORMATTED_STRING",
    ).execute()
    return resp.get("values", [])
