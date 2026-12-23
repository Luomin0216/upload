"""Record a bounded vocabulary of worker phases without exposing tool output."""
import logging
import re
import threading
import time


class Progress(logging.Handler):
    """Capture only fixed phase names emitted by this single worker."""
    def __init__(self,db):
        super().__init__()
        self.db=db
        self.current=threading.local()

    def begin(self,event):
        self.current.task=None
        p=event["project"]
        i=event.get("issue")
        if i:
            self.current.task=(p,i)

    def emit(self, record):
        task=getattr(self.current,"task",None)
        if not task:
            return
        match=re.search(r"phase=([a-z_]+)",str(record.msg))
        if not match:
            return
        try:
            with self.db.conn() as c:
                c.execute("INSERT INTO wb_progress(project,issue,phase,created) VALUES(?,?,?,?)",
                          (*task,match[1],time.time()))
        except Exception:
            # Progress display must not affect the execution of a write.
            pass
