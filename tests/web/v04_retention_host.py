"""Use fresh committed synthetic results and a second OS process for cold reads."""
import json
from pathlib import Path
import sys

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture
from data_kratos.clients.web import Web
from data_kratos.runtime.api import delete_session, fork_session
from test_v04_retention import seed, details

root = Path(sys.argv[1])
app = fixture.__wrapped__(root/"data", root/"config")
state = root/"seed.json"
if not state.exists():
    sid, source, summary = seed(app)
    answer = details(app, sid)
    child = fork_session(app, sid, "inherit", answer["answer_id"], True)["session_id"]
    state.write_text(json.dumps(dict(sid=sid, source=source, child=child, summary=summary,
                                     aid=answer["answer_id"], refs=answer["products"])))
else:
    saved = json.loads(state.read_text())
    delete_session(app, saved["sid"])
    read = Path.read_bytes

    def guarded(path):
        if path.name == saved["source"]["sha256"]:
            (root/"unexpected-source-read").touch()
            raise AssertionError("original file accessed")
        return read(path)
    Path.read_bytes = guarded

server, _ = Web(app).listen()
with server:
    print(json.dumps(dict(entry=server.entry_url(), **json.loads(state.read_text()))), flush=True)
    server.serve_forever()
