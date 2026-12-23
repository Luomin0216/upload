from pathlib import Path
from core import DB,env
import json
# Local-only operator diagnostic; contains raw issue events/comments; keep private.
print(json.dumps(DB(Path(env("DATA_DIR","./data"))/"state.db").status(),ensure_ascii=False,indent=2))
