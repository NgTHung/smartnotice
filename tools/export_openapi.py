"""Write the contract used by frontend development from the live route definitions."""

import json
from pathlib import Path

from smartnotice.app.api import create_app

if __name__ == "__main__":
    Path("docs/openapi.json").write_text(
        json.dumps(create_app().openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
