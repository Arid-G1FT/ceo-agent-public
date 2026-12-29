"""V2 coordinator HTTP boundary; production router has no implicit model."""
import os

from fastapi import APIRouter, Depends, HTTPException, Request

from packages.contracts.v2 import MemoryCandidate, ResponseInput, SessionInput
from services.control_plane.store import Store
from services.coordinator.core import COORDINATOR, LOCK, Coordinator, guard, reject_unknown_query, utc
from services.coordinator.schemas import ConversationMessage, Correction, OpenItemInput, ProfilePatch, SchedulePatch, ThreadInput, TriggerInput, TriggerClaim, TriggerAssessment, WatchdogInput
from packages.contracts.schemas import now


def build_router(kernel=None, model=None):
    def get_service():
        from services.control_plane.coordinator_gateway import KernelGateway
        from services.coordinator.web_provider import configured_model, WebProviderError
        try:
            selected_model = model if model is not None else configured_model()
        except WebProviderError:
            raise HTTPException(503, 'Web Provider configuration is unsupported') from None
        db = kernel.store if kernel is not None and hasattr(kernel, 'store') else Store()
        return Coordinator(db, kernel if kernel is not None else KernelGateway(db), selected_model)

    router = APIRouter(prefix='/api/v2/coordinator', tags=['personal-agent'])

    @router.get('/status')
    def status(service=Depends(get_service)):
        return {'coordinator_id': COORDINATOR, 'provider_status': 'CONFIGURED' if service.model else 'UNCONFIGURED', 'identity_assurance': 'LOCAL_MAPPING_NOT_AUTHENTICATED', 'background_inference': False}

    @router.post('/sessions')
    def session(body: SessionInput, service=Depends(get_service)):
        return service.session(body)

    @router.post('/threads')
    def create_thread(body: ThreadInput, service=Depends(get_service)):
        guard(body.model_dump()); service.get('coordinator_sessions', body.session_id)
        return service.insert('coordinator_threads', {**body.model_dump(), 'coordinator_id': COORDINATOR})

    @router.get('/threads')
    def threads(request: Request, session_id: str, service=Depends(get_service)):
        reject_unknown_query(request, ('session_id',)); service.get('coordinator_sessions', session_id)
        rows = service.owned('coordinator_threads')
        if request.headers.get('X-Workbench-View') == 'read':
            rows = [row for row in rows if row['session_id'] == session_id]
        return {'items': rows}

    @router.get('/threads/{thread_id}')
    def history(thread_id: str, service=Depends(get_service)):
        return service.history(thread_id)

    @router.post('/messages')
    def message(body: ConversationMessage, service=Depends(get_service)):
        return service.message(body)

    @router.post('/messages/{message_id}/respond')
    def respond(message_id: str, body: ResponseInput, service=Depends(get_service)):
        return service.respond(message_id, body)

    @router.post('/drafts/{action}')
    def drafts(action: str, body: dict, request: Request, service=Depends(get_service)):
        if action != 'answer' and (os.environ.get('CEO_AGENT_PLANNING') != '1'
                                   or os.environ.get('CEO_AGENT_LOCAL_DRAFTS') != '1'):
            raise HTTPException(403, 'Local drafts disabled')
        if (service.store.backend != 'sqlite' or not request.client or request.client.host != '127.0.0.1'
                or request.url.hostname != '127.0.0.1' or any(h in request.headers for h in
                ('origin', 'forwarded', 'x-forwarded-for', 'x-forwarded-host'))):
            raise HTTPException(403, 'Local host only')
        from services.control_plane.planning.drafts import dispatch
        return dispatch(service, action, body)

    @router.get('/profile')
    def profile(request: Request, service=Depends(get_service)):
        reject_unknown_query(request)
        return service.profile()

    @router.patch('/profile')
    def patch_profile(body: ProfilePatch, service=Depends(get_service)):
        data = body.model_dump(exclude_unset=True)
        if any(value is None for value in data.values()):
            raise HTTPException(422, 'Profile fields cannot be null')
        return service.patch_profile(data)

    @router.get('/memories')
    def memories(request: Request, query: str = '', service=Depends(get_service)):
        reject_unknown_query(request, ('query',))
        return {'items': service.memories(query)}

    @router.post('/memories')
    def add_memory(body: MemoryCandidate, service=Depends(get_service)):
        return service.add_memory(body)

    @router.get('/memories/conflicts')
    def conflicts(service=Depends(get_service)):
        return {'items': service.owned('coordinator_conflicts')}

    @router.post('/memories/{memory_id}/correct')
    def correct(memory_id: str, body: Correction, service=Depends(get_service)):
        return service.correct_memory(memory_id, body)

    @router.get('/briefing')
    def briefing(request: Request, service=Depends(get_service)):
        return service.briefing(update_index=request.headers.get('X-Workbench-View') != 'read')

    @router.post('/open-items')
    def open_item(body: OpenItemInput, service=Depends(get_service)):
        guard(body.model_dump())
        return service.insert('coordinator_open_items', {**body.model_dump(), 'status': 'OPEN'})

    @router.get('/schedules')
    def schedules(service=Depends(get_service)):
        return {'items': service.owned('coordinator_schedules')}

    @router.patch('/schedules/{schedule_id}')
    def patch_schedule(schedule_id: str, body: SchedulePatch, service=Depends(get_service)):
        from services.coordinator.core import require_local
        from services.control_plane.host import locked
        with LOCK, service.store.transaction():
            locked(service.store)
            item = service.get('coordinator_schedules', schedule_id)
            require_local(service.store, item.get('project_id'))
            return service.store.update('coordinator_schedules', schedule_id, body.model_dump(), item['version'])

    @router.post('/triggers')
    def trigger(body: TriggerInput, service=Depends(get_service)):
        return service.trigger(body)

    @router.get('/triggers')
    def list_triggers(request: Request, service=Depends(get_service)):
        reject_unknown_query(request)
        return {'items': service.trigger_summaries()}

    @router.post('/triggers/claim')
    def claim_trigger(body: TriggerClaim, service=Depends(get_service)):
        return service.claim_trigger(body)

    @router.post('/triggers/{trigger_id}/assessment')
    def assess_trigger(trigger_id: str, body: TriggerAssessment, service=Depends(get_service)):
        return service.assess_trigger(trigger_id, body)

    @router.post('/watchdog')
    def watchdog(body: WatchdogInput, service=Depends(get_service)):
        return service.watchdog(body.stale_seconds)

    return router


def run_due_triggers(kernel=None, model=None):
    """Called by the host scheduler, never a background model loop or notifier.

    Deterministic Gate records due local reminders. PASS exposes assessment work
    to the host; this function never fabricates semantic/model assessments.
    """
    from services.control_plane.coordinator_gateway import KernelGateway
    db = kernel.store if kernel is not None and hasattr(kernel, 'store') else Store()
    service = Coordinator(db, kernel if kernel is not None else KernelGateway(db), model)
    items = []
    from services.coordinator.core import primary
    for schedule in service.owned('coordinator_schedules'):
        if schedule.get('project_id') and primary(db, schedule['project_id'])['kind'] != 'self':
            continue
        if schedule['status'] == 'ACTIVE' and utc(schedule['due_at']) <= now():
            items.append(service.trigger(TriggerInput(kind='schedule', source_id=schedule['schedule_id'], dedupe_key='schedule:'+schedule['schedule_id']+':'+schedule['due_at'], fingerprint=schedule['due_at'], due_at=schedule['due_at'])))
    return {'items': items}
