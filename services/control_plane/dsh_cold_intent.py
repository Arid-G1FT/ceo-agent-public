"""Immutable choices for one dedicated physical store. A visible offer is *not* approval or provider authority."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
from threading import Lock,RLock,local
from uuid import UUID,uuid4
import re

from packages.contracts.schemas import now
from . import dsh_cold_desktop as desktop,dsh_cold_history as history,dsh_cold_scope as core
from . import local_workbench,native_bootstrap_meter as bootstrap,native_direct_meter as direct,planning
from .dsh_native_team import DshProjectClient
from .host_common import fingerprint,get
from .owner_return import ExistingOwnerStore
from .store import Store

ROLES=("lead","manager","worker","reviewer")
NOTICE=("机主核验后，仅对原隔离项目退役已识别的旧工作进程，将已验收资料保留在原物理库，旧程序不再能写。"
        "四个新的 DSH 席位各允许一次无工具身份探针，负责人另有一次只读新提案。"
        "SDK 输出参数和逻辑轮次有限；外部 API 实际请求、重试、输入、总 token、金额均无硬上限；实际账单待结。"
        "旧挂账不重新请求；任何新请求无法确认则立即停。此授权不能写业务文件、实施、派工或发布。")
REVIEW_NOTICE="额外允许一次、且仅一次由另一原生席位对本次新提案原件进行只读独立复核；可退回，绝不批准实施。"

def actor(sid):return fingerprint({"harness":"dsh","agent_id":sid,"provider_session_id":sid})

def pins(bank,ids):
    core.check(type(bank) is DshProjectClient and tuple(bank._seats)==ids and len(ids)==4
         and len(set(ids))==4 and all(str(UUID(i))==i and bank._seats[i].session_id==i for i in ids)
         and bank.live() and len({s._pipe._proc.pid for s in bank._seats.values()})==4,"private native seats unavailable")
    seats=tuple(bank._seats.values())
    core.check(all(not a.is_relative_to(b) and not b.is_relative_to(a) for i,s in enumerate(seats)
       for t in seats[i+1:] for a in s.private_paths for b in t.private_paths),"private seat stores overlap")
    return [bank.startup_evidence(i) for i in ids]

class PrivateStore(Store):
    """Normal first-party Store methods over one held exclusive SQLite connection."""
    def __init__(self,source):
        self.source=source;self.path=source.path;self.backend="sqlite";self._local=local();self.lock=RLock()
    from contextlib import contextmanager
    @contextmanager
    def connect(self):
        with self.lock:
            core.check(self.source.live(),"private writer no longer active")
            with _nested(self):yield self.source._q

from contextlib import contextmanager
@contextmanager
def _nested(store):
    outer=not getattr(store._local,"depth",0)
    store._local.depth=getattr(store._local,"depth",0)+1
    try:
        yield
        if outer and store.source._q.in_transaction:store.source._q.commit()
    except BaseException:
        if outer and store.source._q.in_transaction:store.source._q.rollback()
        raise
    finally:store._local.depth-=1


class OptionalReviewBudgetUnavailable(core.Ineligible):
    """Only the sixth, separately optional logical operation cannot fit the verified original business budget."""

class Intent:
    def __init__(self,prior,bank,*,old_ticket,new_build,expires_at,include_review=False):
        core.check(type(prior) is desktop.Desktop and type(bank) is DshProjectClient and
            bank.pid==prior.pins.project and not bank.actors and not bank._probe_started and not bank._probe_receipts and
            all(s._last_mid is None and not s.confirmed() for s in bank._seats.values()),"actual new unpaid seats required")
        core.check(type(include_review) is bool and new_build==local_workbench.RUNNING_BUILD and
            re.fullmatch('[a-f0-9]{40}',new_build) and new_build!=prior.pins.build and
            isinstance(expires_at,datetime) and expires_at.tzinfo and now()<expires_at<=now()+timedelta(hours=2),
            "incorrect build or time-limited scope")
        self.prior=prior;self.bank=bank;self.project=bank.pid;self.path=prior.pins.database
        self.old=old_ticket;self.build=new_build;self.expiry=expires_at.astimezone(timezone.utc)
        self.review=include_review;self.ids=tuple(bank._seats);self.tickets=tuple(str(uuid4()) for _ in range(6 if include_review else 5))
        self.db=None;self._used=False;self.lock=Lock();self.witness=prior.attestation
        self.terms,self.packet=self._compile(ExistingOwnerStore(self.path))
        self.digest=fingerprint(self.terms)

    def _compile(self,db):
        h=history.snapshot(db,self.project,ticket=self.old)
        s=get(db,'planning_cases',self.project);old=get(db,'settings',bootstrap._KEY+self.project)['terms']['pending']
        seen=pins(self.bank,self.ids);prior=self.prior.pins
        core.check((h['old_build'],h['old_instance'])==(prior.build,prior.instance) and
              get(db,'settings',local_workbench.INSTANCE)['instance']==prior.instance and not self.bank.actors and
              all(x['sid'] not in {a['agent'] for a in h['original_roles']} for x in seen) and
              len({r['overlay'] for r in seen})==4 and len({r['startup_receipt'] for r in seen})==4,
              "different instance, duplicate or reused native role")
        for i,p in enumerate(seen):
            core.check(all(p[k]==old[i][k] for k in ('executable','archive','api_origin','provider','model','effort','sdk_output_tokens'))
                   and all(re.fullmatch('[a-f0-9]{64}',p[k]) for k in ('executable','archive','overlay','startup_receipt'))
                   and p['startup_receipt'] not in {r['startup_receipt'] for r in old},"incorrect native source or provider")
        b=s['budget'];maxb=s['spec']['budget'];n=1+int(self.review)
        core.check(now()<self.expiry<=datetime.fromisoformat(s['spec']['expires_at']),"original planning scope expired")
        fits = b['requests']+n<=maxb['requests'] and (
            b['tokens']+b['reserved']+b.get('unmeasured_reserved',0)+n*maxb['max_call_tokens']<=maxb['tokens'])
        # Continue all other source/identity/packet checks before classifying an optional-only shortfall.
        source=planning.packet(db,s,s['calls'][-1])
        core.check(not source.get('return_to_dot') and source['mode']=='OFFLINE' and source['kind']=='PROPOSE'
              and set(source['rights'])=={'read_materials','submit_planning_reply'},"not a native read-only proposal")
        packet=direct.planning_payload({**source,'ticket':self.tickets[4],'actor':actor(self.ids[0])})
        packet['assignment']=dict(ticket=self.tickets[4],actor=actor(self.ids[0]),kind='ONE_NEW_COLD_READONLY_PROPOSAL',
                                  old_unresolved=self.old,can_implement=False)
        info=dict(schema='DEDICATED_COLD_OWNER_SCOPE_V2',project=self.project,source=h['digest'],scope=h['planning_scope'],
            goal=get(db,'projects',self.project)['goal'],accepted=h['accepted'],instance=prior.instance,old_build=prior.build,
            exact_updated_normal_writer=self.build,old_physical_file=list(core.identity(self.path)),old_process=self.witness,
            original_ticket=self.old,original_cost='UNKNOWN',billing='EXTERNAL_PENDING',provider_hard_cap=None,
            expires_at=self.expiry.isoformat(),native_roles=[dict(**a,role=role,actor=actor(a['sid'])) for a,role in zip(seen,ROLES,strict=True)],
            new_tickets=list(self.tickets),fixed_probes=4,new_readonly_proposal=1,extra_independent_review=int(self.review),
            proposal_packet_ref=fingerprint(packet),permits_implementation=False,notice=NOTICE+(REVIEW_NOTICE if self.review else ''))
        if not fits and self.review:raise OptionalReviewBudgetUnavailable("outside original planning limits for one additional independent review")
        core.check(fits,"outside original business planning budget")
        return info,packet

    def preview(self):
        core.check(self.db is None and not self._used and self.prior.observe()==self.witness and
             self._compile(ExistingOwnerStore(self.path))==(self.terms,self.packet),"expired or stale owner offer")
        # return a detached copy, never a caller-owned mutable permissions object
        import copy
        return copy.deepcopy({**self.terms,'digest':self.digest})
