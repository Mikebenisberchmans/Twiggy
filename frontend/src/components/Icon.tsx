const PATHS = {
  bars: <path d="M4 14a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v7H4zm6-5a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v12h-4zm6-5a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v17h-4z" />,
  group: <><circle cx="9" cy="7" r="3.5" /><path d="M2 19c0-4 3-6.5 7-6.5 1.6 0 3 .4 4.100 1.100A7 7 0 0 0 12 20H2z" /><circle cx="17.500" cy="16.500" r="6" /><text x="17.500" y="19.700" textAnchor="middle" fontSize="9" fontWeight="700" fill="#fff">G</text></>,
  basket: (
    <g fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M7 10a5 6.5 0 0 1 10 0M3 10h18M4.5 10l1.6 8.6a1.8 1.8 0 0 0 1.8 1.4h8.2a1.8 1.8 0 0 0 1.8-1.4L19.500 10M9 13.500v3M12 13.500v3M15 13.500v3" />
    </g>
  ),
  box: <path d="m12 2 9 4.500v11L12 22l-9-4.500v-11zm0 2.200L6 7l6 3 6-3zM5 9v7.300l6 3v-7.300zm14 0-6 3v7.300l6-3z" />,
  mic: <path d="M12 15a3.500 3.500 0 0 0 3.500-3.500v-6a3.500 3.500 0 0 0-7 0v6A3.500 3.500 0 0 0 12 15zm-7-4h2a5 5 0 0 0 10 0h2a7 7 0 0 1-6 6.900V22h-2v-4.100A7 7 0 0 1 5 11z" />,
  stop: <rect x="6" y="6" width="12" height="12" rx="3" />,
  send: <path d="M3 20.500 22 12 3 3.500V10l12 2-12 2z" />,
}
export function Icon({ name }: { name: keyof typeof PATHS }) {
  return <svg className="icon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">{PATHS[name]}</svg>
}
