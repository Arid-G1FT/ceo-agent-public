"""Read-only return from the original owner tab. No client-supplied target, grant or model action."""
from contextlib import contextmanager
from http.client import HTTPException
from threading import Lock
from uuid import UUID

from . import local_kernel
from services.control_plane.dsh_cold_scope import check
from services.control_plane.host_common import fingerprint

class Return:
    def __init__(self, project, instance, build, ports, sockets):
        check(str(UUID(project)) == project and len(ports) == 2 and len(set(ports)) == 2 and
              all(type(p) is int and 1024 <= p <= 65535 for p in ports), "invalid local return route")
        self.project,self.instance,self.build=project,instance,build
        self.ports,self.sockets=tuple(ports),tuple(sockets)
        self.lock=Lock();self.server=None;self.closed=False

    def held(self):
        try:
            return len(self.sockets)==2 and all(s.fileno()>=0 and s.getsockname()==("127.0.0.1",p)
                                               for s,p in zip(self.sockets,self.ports,strict=True))
        except OSError:
            return False

    @contextmanager
    def live(self,server,sockets):
        with self.lock:
            check(not self.closed and self.server is None and tuple(sockets)==self.sockets and self.held(),
                  "not the installed ordinary listeners")
            self.server=server
        try:yield
        finally:self.stop()

    def stop(self):
        with self.lock:
            self.closed=True
            if self.server is not None:self.server.should_exit=True

    def status(self,view):
        if (view.get('stage'),view.get('result'))!=('CLOSED_PLANNING_ONLY','AWAITING_APPROVAL'):
            return 'NOT_APPLICABLE'
        with self.lock:
            if self.closed:return 'UNAVAILABLE'
            server=self.server
            if server is None or not server.started:return 'STARTING'
            if server.should_exit or not self.held():return 'UNAVAILABLE'
        try:
            for port in self.ports:
                local_kernel._identity(local_kernel._reader(port),self.instance,self.build)
            read=local_kernel._reader(self.ports[0])
            page=read('/decisions','text/html')
            check(f'<meta name="kernel-release" content="{self.build}/{self.instance}">' in page,"wrong page")
            row=read('/api/v1/workbench/projects/'+self.project);offer=row['approval'];source=offer['source']
            check(row['project_id']==self.project and row['stage']=='AWAITING_APPROVAL' and not row['revoked'] and
                  row['owner_available'] and row['native']['status']=='CONNECTED' and
                  offer['funding']['purpose']=='EXECUTION_ONLY' and not offer['blocked'] and
                  offer['digest']==fingerprint({k:v for k,v in offer.items() if k!='digest'}) and
                  (source['project_id'],source['instance'],source['build'],source['epoch'],source['plan_id'],source['review_id'])
                  == (self.project,self.instance,self.build,view['signed_scope'],view['proposal_receipt'],view['review_receipt']),
                  "not this planning receipt and next decision")
            with self.lock:
                return 'READY' if self.server is server and not self.closed and not server.should_exit and self.held() else 'UNAVAILABLE'
        except (OSError,HTTPException,KeyError,TypeError,ValueError,RuntimeError):
            return 'UNAVAILABLE'

    def destination(self,view):
        check(self.status(view)=='READY',"ordinary decision is not verified")
        return f'http://127.0.0.1:{self.ports[0]}/decisions?project={self.project}'
