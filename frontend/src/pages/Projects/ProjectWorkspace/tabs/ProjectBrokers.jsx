import React, { useEffect, useState } from 'react';
import { UserPlus, X } from 'lucide-react';
import plotService from '../../../../services/plotService';
import { formatCurrency } from '../../../../utils/formatters';
import { cardStyle, cardHeaderStyle, cardTitleStyle, thStyle, tdStyle } from '../../components/dCardStyles';

export default function ProjectBrokers({ project }) {
  const [plots, setPlots] = useState([]);
  const [brokersList, setBrokersList] = useState(() => plotService.getAllBrokers());
  const [paymentsList, setPaymentsList] = useState(() => plotService.getAllPayments());
  const [customersList, setCustomersList] = useState(() => plotService.getAllCustomers());
  const [isAddOpen, setIsAddOpen] = useState(false);
  const [form, setForm] = useState({ name: '', contactPerson: '', phone: '', reraId: '', commission: '2.0' });

  useEffect(() => {
    plotService.getPlotsByProject(project.id).then(setPlots);
    const sync = () => {
      setBrokersList(plotService.getAllBrokers());
      setPaymentsList(plotService.getAllPayments());
      setCustomersList(plotService.getAllCustomers());
    };
    window.addEventListener('landos:brokers-updated', sync);
    window.addEventListener('landos:payments-updated', sync);
    window.addEventListener('landos:customers-updated', sync);
    return () => {
      window.removeEventListener('landos:brokers-updated', sync);
      window.removeEventListener('landos:payments-updated', sync);
      window.removeEventListener('landos:customers-updated', sync);
    };
  }, [project.id]);

  const projectPayments = paymentsList.filter(p => p.projectId === project.id);
  const projectCustomers = customersList.filter(c =>
    c.projectId === project.id || Object.values(c.plotProjects || {}).includes(project.id)
  );

  const brokerIds = new Set([
    ...plots.map(p => p.brokerId).filter(Boolean),
    ...projectPayments.map(p => p.brokerId).filter(Boolean),
    ...projectCustomers.map(c => c.brokerId).filter(Boolean),
  ]);

  const brokers = brokersList.filter(b =>
    brokerIds.has(b.id) ||
    b.projectId === project.id ||
    (Array.isArray(b.assignedProjects) && b.assignedProjects.includes(project.id))
  );

  const getDeals = (bid) => {
    const plotDeals = plots.filter(p => p.brokerId === bid && (p.status === 'Sold' || p.status === 'Reserved')).length;
    if (plotDeals > 0) return plotDeals;
    return new Set(projectPayments.filter(p => p.brokerId === bid).map(p => p.plotNo || p.plotId)).size;
  };

  const getRevenue = (bid) => {
    const plotRev = plots.filter(p => p.brokerId === bid && p.status === 'Sold').reduce((s, p) => s + Number(p.price || 0), 0);
    if (plotRev > 0) return plotRev;
    return projectPayments.filter(p => p.brokerId === bid && p.status === 'Completed').reduce((s, p) => s + Number(p.amount || 0), 0);
  };

  const getCommission = (bid, rate) => getRevenue(bid) * (Number(rate || 2) / 100);

  const handleAddBroker = (e) => {
    e.preventDefault();
    if (!form.name.trim()) return;
    plotService.addBroker({
      name: form.name.trim(),
      contactPerson: form.contactPerson.trim() || form.name.trim(),
      phone: form.phone.trim(),
      reraId: form.reraId.trim(),
      commission: Number(form.commission) || 2.0,
      projectId: project.id,
      assignedProjects: [project.id],
    });
    setBrokersList(plotService.getAllBrokers());
    setIsAddOpen(false);
    setForm({ name: '', contactPerson: '', phone: '', reraId: '', commission: '2.0' });
  };

  return (
    <div style={cardStyle} className="mobile-card-compact">
      <div style={cardHeaderStyle}>
        <div>
          <div style={cardTitleStyle}>Brokers — {project.name}</div>
          <div style={{ fontSize: '0.65rem', color: 'var(--df-text-muted)' }}>{brokers.length} brokers in this project</div>
        </div>
        <button
          onClick={() => setIsAddOpen(true)}
          style={{
            display: 'inline-flex', alignItems: 'center', gap: '6px', padding: '6px 12px',
            borderRadius: '6px', background: 'var(--df-accent)', color: '#ffffff', border: 'none',
            fontSize: '0.74rem', fontWeight: 800, cursor: 'pointer'
          }}
        >
          <UserPlus style={{ width: '13px', height: '13px' }} /> Add Broker
        </button>
      </div>
      <div className="table-responsive-container">
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              {['Broker', 'RERA ID', 'Deals', 'Sales Value', 'Commission', 'Rate', 'Status'].map((h, i) => (
                <th key={h} style={{ ...thStyle, textAlign: i >= 2 ? 'right' : 'left' }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {brokers.length === 0 ? (
              <tr><td colSpan={7} style={{ ...tdStyle, textAlign: 'center', color: 'var(--df-text-muted)', padding: '28px' }}>No brokers assigned to {project.name} yet.</td></tr>
            ) : brokers.map(b => {
              const comm = getCommission(b.id, b.commission);
              return (
                <tr key={b.id}
                  onMouseEnter={e => e.currentTarget.style.backgroundColor = 'var(--df-table-hover)'}
                  onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}
                >
                  <td style={tdStyle}>
                    <div style={{ fontWeight: 600, fontSize: '0.78rem', color: 'var(--df-text)' }}>{b.name}</div>
                    <div style={{ fontSize: '0.62rem', color: 'var(--df-text-muted)' }}>{b.contactPerson || b.agency || 'Partner'}</div>
                  </td>
                  <td style={{ ...tdStyle, fontFamily: 'monospace', fontSize: '0.72rem', color: 'var(--df-text-muted)' }}>{b.reraId || '—'}</td>
                  <td style={{ ...tdStyle, textAlign: 'right', fontFamily: 'monospace', fontWeight: 800, fontSize: '0.82rem', color: 'var(--df-text)' }}>{getDeals(b.id)}</td>
                  <td style={{ ...tdStyle, textAlign: 'right', fontFamily: 'monospace', fontWeight: 700, fontSize: '0.78rem', color: 'var(--df-text)' }}>{formatCurrency(getRevenue(b.id))}</td>
                  <td style={{ ...tdStyle, textAlign: 'right', fontFamily: 'monospace', fontSize: '0.75rem', fontWeight: 700, color: 'var(--df-success)' }}>{formatCurrency(comm)}</td>
                  <td style={{ ...tdStyle, textAlign: 'right', fontFamily: 'monospace', fontSize: '0.72rem', color: 'var(--df-text-muted)' }}>{b.commission}%</td>
                  <td style={{ ...tdStyle, textAlign: 'right' }}>
                    <span style={{ padding: '2px 7px', borderRadius: '4px', fontSize: '0.6rem', fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.04em', background: (b.status || 'Active') === 'Active' ? 'rgba(21,128,61,0.08)' : 'rgba(100,116,139,0.08)', color: (b.status || 'Active') === 'Active' ? 'var(--df-success)' : '#64748b' }}>{b.status || 'Active'}</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {isAddOpen && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999, background: 'rgba(0,0,0,0.65)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '16px', backdropFilter: 'blur(4px)'
        }}>
          <div style={{
            background: 'var(--df-card-bg)', border: '1px solid var(--df-card-border)',
            borderRadius: '10px', width: 'min(420px, 94vw)', padding: '16px 18px', boxShadow: 'var(--df-shadow-xl)'
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
              <span style={{ fontSize: '0.9rem', fontWeight: 800, color: 'var(--df-text)' }}>Add Broker — {project.name}</span>
              <button onClick={() => setIsAddOpen(false)} style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--df-text-muted)' }}>
                <X style={{ width: '16px', height: '16px' }} />
              </button>
            </div>
            <form onSubmit={handleAddBroker} style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <input required placeholder="Agency / Broker Name *" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              <input placeholder="Contact Person" value={form.contactPerson} onChange={e => setForm({ ...form, contactPerson: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              <div className="responsive-form-grid-2" style={{ gap: '8px' }}>
                <input placeholder="Phone" value={form.phone} onChange={e => setForm({ ...form, phone: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
                <input placeholder="RERA ID" value={form.reraId} onChange={e => setForm({ ...form, reraId: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              </div>
              <input type="number" step="0.1" min="0" placeholder="Commission %" value={form.commission} onChange={e => setForm({ ...form, commission: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '6px' }}>
                <button type="button" onClick={() => setIsAddOpen(false)} style={{ padding: '6px 12px', borderRadius: '5px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', color: 'var(--df-text)', fontWeight: 700, fontSize: '0.74rem', cursor: 'pointer' }}>Cancel</button>
                <button type="submit" style={{ padding: '6px 14px', borderRadius: '5px', background: 'var(--df-accent)', border: 'none', color: '#fff', fontWeight: 800, fontSize: '0.74rem', cursor: 'pointer' }}>Save Broker</button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
