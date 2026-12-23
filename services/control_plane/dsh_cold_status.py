"""Non-mutating, content-free restart diagnosis for a known dedicated cold recovery store."""
from contextlib import closing
from pathlib import Path
import json
from . import dsh_cold_scope as safe
from .host_common import fingerprint

def inspect(path, project):
    """No socket, owner ceremony, update, schema generation, protected key read or provider invocation."""
    from .dsh_cold_control import scope_key
    p=Path(path)
    with safe.inspect_only(p) as db:
        n,m=db.execute("SELECT count(*),sum(id=?) FROM projects",(project,)).fetchone()
        safe.check(n==m==1,"not the one dedicated original project")
        marker=db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ceo_verified_cold_epoch'").fetchone()
        base=dict(project=project,read_only=True,may_charge=False,may_dispatch=False,
                  implementation_approved=False,may_replay=False)
        if not marker:return dict(**base,stage='NO_COMMITTED_RECOVERY')
        epochs=db.execute("SELECT epoch FROM ceo_verified_cold_epoch").fetchall()
        safe.check(len(epochs)==1,'missing or ambiguous recovery epoch')
        def row(tab,key):
            r=db.execute(f'SELECT data FROM {tab} WHERE id=?',(key,)).fetchone()
            return json.loads(r[0]) if r else None
        epoch=epochs[0][0]
        record=row('settings',scope_key(project));case=row('planning_cases',project)
        safe.check(record and case and record['phase'] in {'PRIVATE_RECOVERY','ORDINARY_HANDOFF_READY'} and
                   record['scope']['project']==project and fingerprint(record['scope'])==epoch,'recovery evidence inconsistent')
        terms=record['scope'];tickets=terms['new_tickets']
        safe.check(len(tickets) in (5,6) and len(tickets)==len(set(tickets)) and terms['original_ticket'] not in tickets,
                   'recovery ticket sequence inconsistent')
        from . import native_direct_meter as direct
        old=row('settings',direct._row_id(project,terms['original_ticket']))
        safe.check(old and old['phase']=='STARTED','original unresolved charge no longer verifiable')
        chain=[]
        for ticket in tickets:
            meter=row('settings','meter:cold-v2:'+ticket)
            if not meter:
                chain.append('NOT_BOOKED')
                continue
            safe.check(meter['phase'] in ('RESERVED','STARTED','OBSERVED','OBSERVED_REJECTED','OBSERVED_AFTER_EXPIRY') and
                       meter['request']['project']==project and meter['request']['scope']==epoch and
                       meter['request']['ticket']==ticket,'ambiguous metering evidence')
            chain.append(meter['phase'])
        phase=record['phase']
        unresolved=any(x in ('STARTED','RESERVED') for x in chain)
        if phase=='ORDINARY_HANDOFF_READY':
            safe.check(chain==['OBSERVED']*len(chain),'incomplete terminal evidence')
            stage='NORMAL_REOPEN_REQUIRES_PROTECTED_RECEIPT'
        elif 'OBSERVED_AFTER_EXPIRY' in chain:stage='PAID_OBSERVED_AFTER_EXPIRY_NO_RETRY'
        elif 'OBSERVED_REJECTED' in chain:stage='PAID_OBSERVED_REJECTED_NO_RETRY'
        elif unresolved:stage='WAIT_OR_HOLD_UNRESOLVED_NO_RETRY'
        else:stage='PRIVATE_LIVENESS_NOT_PROVEN_NO_AUTOMATIC_RESTART'
        return dict(**base,stage=stage,planning_stage=case['stage'],logical_steps=chain,
                    original_charge='UNKNOWN',new_external_invoice='NOT_VERIFIED')
