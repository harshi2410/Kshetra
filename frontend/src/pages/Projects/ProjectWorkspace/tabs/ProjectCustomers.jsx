import React, { useEffect, useState } from 'react';
import { Link, useInRouterContext } from 'react-router-dom';
import { UserPlus, X, MapPin } from 'lucide-react';
import plotService from '../../../../services/plotService';
import { formatCurrency } from '../../../../utils/formatters';
import { cardStyle, cardHeaderStyle, cardTitleStyle, thStyle, tdStyle } from '../../components/dCardStyles';

export default function ProjectCustomers({ project }) {
  const inRouter = useInRouterContext();
  const [plots, setPlots] = useState([]);
  const [allCustomers, setAllCustomers] = useState(() => plotService.getAllCustomers());
  const [allPayments, setAllPayments] = useState(() => plotService.getAllPayments());
  const [isAddModalOpen, setIsAddModalOpen] = useState(false);
  const [form, setForm] = useState({ name: '', phone: '', email: '', city: 'Pune', plotNo: '', initialPayment: '' });

  useEffect(() => {
    plotService.getPlotsByProject(project.id).then(setPlots);
  }, [project.id]);

  useEffect(() => {
    const sync = () => {
      setAllCustomers(plotService.getAllCustomers());
      setAllPayments(plotService.getAllPayments());
      plotService.getPlotsByProject(project.id).then(setPlots);
    };
    window.addEventListener('landos:customers-updated', sync);
    window.addEventListener('landos:payments-updated', sync);
    window.addEventListener('landos:plots-updated', sync);
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener('landos:customers-updated', sync);
      window.removeEventListener('landos:payments-updated', sync);
      window.removeEventListener('landos:plots-updated', sync);
      window.removeEventListener('storage', sync);
    };
  }, [project.id]);

  const customerIds = [...new Set([
    ...plots.map(p => p.customerId).filter(Boolean),
    ...allPayments.filter(p => p.projectId === project.id).map(p => p.customerId).filter(Boolean),
  ])];
  const customers = allCustomers.filter(c => customerIds.includes(c.id) || c.projectId === project.id);

  const getCustomerSummary = (cust) =>
    plotService.getCustomerSummary(cust, project.id, allPayments, plots);

  const getPaid = (custId) => {
    const cust = allCustomers.find(c => c.id === custId);
    return getCustomerSummary(cust).paid;
  };

  const getOutstanding = (custId) => {
    const cust = allCustomers.find(c => c.id === custId);
    return getCustomerSummary(cust).pending;
  };

  const getCustomerPlots = (cust) => getCustomerSummary(cust).plotLabels;

  const getSeller = (cust) => getCustomerSummary(cust).brokerName;

  const renderLayoutLink = (plotLabel, content, style) => {
    const targetUrl = plotLabel && plotLabel !== '—'
      ? `/projects/${project.id}/layout?plot=${encodeURIComponent(plotLabel)}`
      : `/projects/${project.id}/layout`;
    if (inRouter) {
      return <Link to={targetUrl} style={style}>{content}</Link>;
    }
    return <a href={targetUrl} style={style}>{content}</a>;
  };

  const handleAddCustomer = (e) => {
    e.preventDefault();
    if (!form.name.trim() || !form.phone.trim()) return;
    plotService.addCustomer({
      name: form.name,
      phone: form.phone,
      email: form.email,
      city: form.city,
      projectId: project.id,
      plotNo: form.plotNo,
      initialPayment: form.initialPayment ? Number(form.initialPayment) : 0,
    });
    setAllCustomers(plotService.getAllCustomers());
    setAllPayments(plotService.getAllPayments());
    plotService.getPlotsByProject(project.id).then(setPlots);
    setIsAddModalOpen(false);
    setForm({ name: '', phone: '', email: '', city: 'Pune', plotNo: '', initialPayment: '' });
  };

  return (
    <div style={cardStyle} className="mobile-card-compact">
      <div style={cardHeaderStyle}>
        <div>
          <div style={cardTitleStyle}>Customers — {project.name}</div>
          <div style={{ fontSize: '0.65rem', color: 'var(--df-text-muted)' }}>{customers.length} customers in this project</div>
        </div>
        <button
          onClick={() => setIsAddModalOpen(true)}
          style={{
            display: 'inline-flex', alignItems: 'center', gap: '6px', padding: '6px 12px',
            borderRadius: '6px', background: 'var(--df-accent)', color: '#ffffff', border: 'none',
            fontSize: '0.74rem', fontWeight: 800, cursor: 'pointer'
          }}
        >
          <UserPlus style={{ width: '13px', height: '13px' }} /> Add Customer
        </button>
      </div>
      <div className="table-responsive-container">
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              {['Customer', 'Phone', 'Seller / Broker', 'Plot', 'Total Paid', 'Outstanding', 'Layout'].map((h, i) => (
                <th key={h} style={{ ...thStyle, textAlign: (i === 4 || i === 5) ? 'right' : 'left' }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {customers.length === 0 ? (
              <tr><td colSpan={7} style={{ ...tdStyle, textAlign: 'center', color: 'var(--df-text-muted)', padding: '28px' }}>No customers assigned to plots in this project yet.</td></tr>
            ) : customers.map(c => {
              const custPlots = getCustomerPlots(c);
              const primaryPlot = custPlots[0] || '—';
              return (
                <tr key={c.id}
                  onMouseEnter={e => e.currentTarget.style.backgroundColor = 'var(--df-table-hover)'}
                  onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}
                >
                  <td style={tdStyle}><div style={{ fontWeight: 600, fontSize: '0.78rem', color: 'var(--df-text)' }}>{c.name}</div><div style={{ fontSize: '0.62rem', color: 'var(--df-text-muted)' }}>{c.email || '—'}</div></td>
                  <td style={{ ...tdStyle, fontFamily: 'monospace', fontSize: '0.72rem' }}>{c.phone}</td>
                  <td style={{ ...tdStyle, fontSize: '0.72rem', color: 'var(--df-text-muted)' }}>{getSeller(c)}</td>
                  <td style={{ ...tdStyle, fontFamily: 'monospace', fontWeight: 700, fontSize: '0.75rem', color: 'var(--df-accent)' }}>
                    {custPlots.length > 0 ? (
                      <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                        {custPlots.map(pl => (
                          <React.Fragment key={pl}>
                            {renderLayoutLink(pl, pl, {
                              padding: '2px 7px', borderRadius: '4px', background: 'var(--df-accent-soft)',
                              color: 'var(--df-accent)', textDecoration: 'none', fontWeight: 800
                            })}
                          </React.Fragment>
                        ))}
                      </div>
                    ) : '—'}
                  </td>
                  <td style={{ ...tdStyle, textAlign: 'right', fontFamily: 'monospace', fontWeight: 700, fontSize: '0.78rem', color: 'var(--df-success)' }}>{formatCurrency(getPaid(c.id))}</td>
                  <td style={{ ...tdStyle, textAlign: 'right', fontFamily: 'monospace', fontSize: '0.78rem', color: '#d97706' }}>{formatCurrency(getOutstanding(c.id))}</td>
                  <td style={tdStyle}>
                    {renderLayoutLink(
                      primaryPlot,
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                        <MapPin style={{ width: '11px', height: '11px' }} /> View Plot{custPlots.length > 1 ? `s (${custPlots.length})` : ''}
                      </span>,
                      {
                        display: 'inline-flex', alignItems: 'center', padding: '3px 8px', borderRadius: '4px',
                        border: '1px solid var(--df-border)', background: 'var(--df-bg)', color: 'var(--df-text)',
                        fontSize: '0.68rem', fontWeight: 700, textDecoration: 'none'
                      }
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {isAddModalOpen && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999, background: 'rgba(0,0,0,0.65)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '16px', backdropFilter: 'blur(4px)'
        }}>
          <div style={{
            background: 'var(--df-card-bg)', border: '1px solid var(--df-card-border)',
            borderRadius: '10px', width: 'min(440px, 94vw)', padding: '16px 18px', boxShadow: 'var(--df-shadow-xl)'
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
              <span style={{ fontSize: '0.9rem', fontWeight: 800, color: 'var(--df-text)' }}>Add Customer — {project.name}</span>
              <button onClick={() => setIsAddModalOpen(false)} style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--df-text-muted)' }}>
                <X style={{ width: '16px', height: '16px' }} />
              </button>
            </div>
            <form onSubmit={handleAddCustomer} style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <input required placeholder="Customer Name *" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              <input required placeholder="Phone *" value={form.phone} onChange={e => setForm({ ...form, phone: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              <input placeholder="Email" value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                <input placeholder="City" value={form.city} onChange={e => setForm({ ...form, city: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }} />
                <input
                  placeholder="Plot No (e.g. P-01)"
                  list={`proj-cust-plots-${project.id}`}
                  value={form.plotNo}
                  onChange={e => setForm({ ...form, plotNo: e.target.value })}
                  style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem' }}
                />
                <datalist id={`proj-cust-plots-${project.id}`}>
                  {plots.map(pl => {
                    const label = pl.plotNo || pl.plotNumber;
                    if (!label) return null;
                    return <option key={pl.id || label} value={label}>{label}{pl.status ? ` (${pl.status})` : ''}</option>;
                  })}
                </datalist>
              </div>
              <input type="number" min="0" placeholder="Initial Payment ₹ (optional, syncs to Payments)" value={form.initialPayment} onChange={e => setForm({ ...form, initialPayment: e.target.value })} style={{ height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-accent)', fontWeight: 700, fontSize: '0.78rem' }} />
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '6px' }}>
                <button type="button" onClick={() => setIsAddModalOpen(false)} style={{ padding: '6px 12px', borderRadius: '5px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', color: 'var(--df-text)', fontWeight: 700, fontSize: '0.74rem', cursor: 'pointer' }}>Cancel</button>
                <button type="submit" style={{ padding: '6px 14px', borderRadius: '5px', background: 'var(--df-accent)', border: 'none', color: '#fff', fontWeight: 800, fontSize: '0.74rem', cursor: 'pointer' }}>Save Customer</button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
