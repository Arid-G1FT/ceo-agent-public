export type Item = Record<string, unknown>;
export type Thread = { thread_id: string; title: string; session_id: string };
export type Memory = { memory_id: string; normalized_key: string; statement: string; version: number; source_refs: Item[]; origin: string; verification_status: string };
export type Message = { message_id: string; role: string; content: string; proposal?: { route: string }; response?: { effect: Item }; source_trigger_id?: string; source_session_id?: string; source_refs?: Item[] };
export type Briefing = { projects: Item[]; open_items: Item[]; decisions: Item[]; routines: Item[]; deliveries: Item[]; reports: Item[]; pending_triggers?: Item[]; routine_reports?: Message[]; review_note: string };
