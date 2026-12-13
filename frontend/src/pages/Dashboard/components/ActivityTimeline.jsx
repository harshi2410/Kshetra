import React, { useMemo } from 'react';
import { CreditCard, FileUp, BookmarkCheck } from 'lucide-react';
import { cardStyle, cardHeaderStyle, cardTitleStyle } from './dCardStyles';

export default function ActivityTimeline({ payments = [], projects = [], documents = [] }) {
  const getProjectName = (pid) => projects.find(p => p.id === pid)?.name || 'Project';

  const activities = useMemo(() => {
    const items = [];

    payments.slice(0, 4).forEach((p) => {
      const isCompleted = p.status === 'Completed';
      items.push({
        id: `pay_${p.id}`,
        icon: isCompleted ? CreditCard : BookmarkCheck,
        title: isCompleted ? 'Payment Received' : 'Installment Scheduled',
        desc: `₹${Number(p.amount || 0).toLocaleString('en-IN')} — ${p.customerName || p.customerId}, Plot ${p.plotNo || p.plotId} (${getProjectName(p.projectId)})`,
        time: p.paidDate || p.dueDate || 'Recent',
        dot: isCompleted ? 'var(--df-success)' : '#d97706',
        sortKey: new Date(p.paidDate || p.createdAt || p.dueDate || 0).getTime(),
      });
    });

    documents.slice(0, 2).forEach((d) => {
      items.push({
        id: `doc_${d.id}`,
        icon: FileUp,
        title: 'Document Verified',
        desc: `${d.name}${d.fileSize ? ` (${d.fileSize})` : ''}`,
        time: d.uploadedAt ? new Date(d.uploadedAt).toLocaleDateString('en-IN') : 'Recent',
        dot: 'var(--df-accent)',
        sortKey: new Date(d.uploadedAt || 0).getTime(),
      });
    });

    return items.sort((a, b) => b.sortKey - a.sortKey).slice(0, 5);
  }, [payments, projects, documents]);

  return (
    <div style={cardStyle}>
      <div style={cardHeaderStyle}>
        <div>
          <div style={cardTitleStyle}>Recent Activity</div>
          <div style={{ fontSize: '0.65rem', color: 'var(--df-text-muted)', marginTop: '1px' }}>
            Latest payments &amp; verified documents
          </div>
        </div>
        <span style={{
          fontSize: '0.58rem', fontWeight: 800, padding: '2px 7px',
          borderRadius: '9999px', letterSpacing: '0.06em', textTransform: 'uppercase',
          backgroundColor: 'rgba(21,128,61,0.1)', color: 'var(--df-success)',
        }}>● LIVE</span>
      </div>

      <div style={{ padding: '4px 0' }}>
        {activities.length === 0 ? (
          <div style={{ padding: '20px', textAlign: 'center', fontSize: '0.75rem', color: 'var(--df-text-muted)' }}>
            No recent activity recorded.
          </div>
        ) : activities.map((act, i) => {
          const Icon = act.icon;
          return (
            <div key={act.id} style={{ position: 'relative', display: 'flex', gap: '10px', padding: '8px 12px' }}
              onMouseEnter={e => e.currentTarget.style.backgroundColor = 'var(--df-table-hover)'}
              onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}
            >
              {i < activities.length - 1 && (
                <div style={{
                  position: 'absolute', left: '19px', top: '28px', bottom: '-4px',
                  width: '1px', backgroundColor: 'var(--df-border)',
                }} />
              )}

              <div style={{
                width: '16px', height: '16px', borderRadius: '50%',
                backgroundColor: act.dot, display: 'flex', alignItems: 'center',
                justifyContent: 'center', flexShrink: 0, marginTop: '2px',
                zIndex: 1,
              }}>
                <Icon style={{ width: '9px', height: '9px', color: '#fff', strokeWidth: 2.5 }} />
              </div>

              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: '8px' }}>
                  <span style={{ fontSize: '0.77rem', fontWeight: 600, color: 'var(--df-text)' }}>
                    {act.title}
                  </span>
                  <span style={{ fontSize: '0.6rem', color: 'var(--df-text-muted)', fontFamily: 'var(--font-mono)', whiteSpace: 'nowrap', flexShrink: 0 }}>
                    {act.time}
                  </span>
                </div>
                <p style={{ fontSize: '0.7rem', color: 'var(--df-text-muted)', marginTop: '1px', lineHeight: 1.4, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {act.desc}
                </p>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
