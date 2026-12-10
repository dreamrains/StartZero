"""Test-only static route adapter installed in the isolated launcher's sitecustomize."""
import mimetypes
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
import shutil
from data_kratos.clients import web

root = Path(os.environ["P03_RUN"])
assert shutil.which("node") is None
web.STATIC = root / "web/out"
assets={"/"+file.relative_to(web.STATIC).as_posix():file for file in (web.STATIC/"_next").rglob("*") if file.is_file()}
original=web._Handler._response
def response(self,method):
    path=urlsplit(self.path).path
    if method=="GET" and path in assets and self.headers.get_all("Host")==[self.server.access.host]:
        file=assets[path]
        mime=mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        return 200,file.read_bytes(),{"Content-Type":mime}
    return original(self,method)
web._Handler._response=response
# The test browser consumes the actual entry printed by serve().
web._open_local_browser=lambda address: None
listen=web.Web.listen
def test_listen(self,*args,**kwargs):
    server,port=listen(self,*args,**kwargs)
    def stop():
        while not (root/"web-stop").exists(): time.sleep(.2)
        server.shutdown()
    threading.Thread(target=stop,daemon=True).start()
    return server,port
web.Web.listen=test_listen
