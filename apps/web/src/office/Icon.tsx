const lines = {
  office: 'M3 21h18M5 21V4h10v17M15 10h5v11M8 8h1m3 0h.1M8 12h1m3 0h.1M9 21v-5h2v5',
  plan: 'M3 6h7l2 2h9v12H3zM3 6V4h7l2 2h7v2',
  people: 'M15 20v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0m4-3a3.5 3.5 0 0 1 0 7m1 2a5 5 0 0 1 5 5v2',
  inbox: 'M3 13l3-9h12l3 9v7H3zM3 13h5l2 3h4l2-3h5',
  list: 'M8 5h13M8 12h13M8 19h13M3 5h.1M3 12h.1M3 19h.1',
  map: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  down: 'M6 9l6 6 6-6', next: 'M9 6l6 6-6 6', back: 'M15 6l-6 6 6 6', close: 'M6 6l12 12M6 18L18 6',
  refresh: 'M20 10A8 8 0 1 0 19 16M20 4v6h-6',
  ticket: 'M5 4h14v16l-3-2-4 2-4-2-3 2zM9 9h6M9 13h4',
  chat: 'M3 5h18v12H10l-5 4v-4H3zM8 10h.1m4 0h.1m4 0h.1',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 6v6l4 2',
  file: 'M5 3h9l5 5v13H5zM13 3v6h6M9 13h6M9 17h4',
  check: 'M4 12l5 5L20 6', pop: 'M6 18L18 6M6 6h12v12',
  lock: 'M5 10h14v11H5zm3 0V7a4 4 0 0 1 8 0v3m-4 4v3',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0zm-2 5 6 6',
  alert: 'M12 3 2 21h20zM12 10v4m0 3v.2',
};

export function Icon({ name }: { name: keyof typeof lines }) {
  return <svg className="ds-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={lines[name]} /></svg>;
}
