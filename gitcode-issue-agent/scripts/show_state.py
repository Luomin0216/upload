from pathlib import Path
from forge.config import env
from forge.storage import DB
import json
# Local-only operator diagnostic; contains raw issue events/comments; keep private.
print(json.dumps(DB(Path(env("DATA_DIR","./data"))/"state.db").status(),ensure_ascii=False,indent=2))
