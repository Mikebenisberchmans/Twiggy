import { api } from '../../api'
import { useAction, useLoad } from './useLoad'

interface Invite {
  group_id: string
  group_name: string
  member_count: number
  status: 'member' | 'pending' | 'open'
}

export function JoinDialog({ token, onClose, onOpen }: { token: string; onClose: () => void; onOpen: (groupId: string) => void }) {
  const path = `/api/invites/${encodeURIComponent(token)}`
  const { data, error, reload } = useLoad<Invite>(path)
  const action = useAction()
  return (
    <div className="overlay">
      <div className="card dialog" role="dialog" aria-label="Group invite">
        {!data ? (
          <p className={error ? 'error' : 'muted'}>{error || 'Checking the invite…'}</p>
        ) : (
          <>
            <h2>{data.group_name}</h2>
            <p className="muted">{data.member_count} {data.member_count === 1 ? 'member' : 'members'}</p>
            {data.status === 'pending' && <p>Request sent. The admin has to approve it.</p>}
            {data.status === 'member' && <p>You are in this group.</p>}
          </>
        )}
        {action.error && <div className="error">{action.error}</div>}
        <div className="row">
          <button className="btn ghost" onClick={onClose}>Close</button>
          {data?.status === 'open' && (
            <button className="btn" disabled={action.busy} onClick={() => action.run(async () => { await api(`${path}/request`, { method: 'POST' }); reload() })}>
              Ask to join
            </button>
          )}
          {data?.status === 'member' && <button className="btn" onClick={() => onOpen(data.group_id)}>Open group</button>}
        </div>
      </div>
    </div>
  )
}
