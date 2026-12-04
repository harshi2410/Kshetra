import React, { useState, useMemo, useEffect } from 'react';
import { Link, useInRouterContext } from 'react-router-dom';
import { Search, Users, UserPlus, Phone, Mail, MapPin, IndianRupee, CreditCard, Filter, ArrowUpRight, X } from 'lucide-react';
import projectsData from '../../data/projects.json';
import plotService from '../../services/plotService';
import projectService from '../../services/projectService';
import { formatCurrency } from '../../utils/formatters';

export default function Customers() {
  const inRouter = useInRouterContext();
  const [customers, setCustomers] = useState(() => plotService.getAllCustomers());
  const [allPayments, setAllPayments] = useState(() => plotService.getAllPayments());
  const [allPlots, setAllPlots] = useState(() => plotService.getAllPlotsLocal());
  const [projects, setProjects] = useState(projectsData);
  const [search, setSearch] = useState('');
  const [projectFilter, setProjectFilter] = useState('ALL');
  const [isAddModalOpen, setIsAddModalOpen] = useState(false);
  const [formError, setFormError] = useState('');
  const [form, setForm] = useState({
    name: '',
    phone: '',
    email: '',
    city: 'Pune',
    address: '',
    pan: '',
    projectId: projectsData[0]?.id || 'proj_001',
    plotNo: '',
    initialPayment: '',
    paymentType: 'Token Advance (10%)',
    paymentMethod: 'RTGS / NEFT',
    initialPaymentStatus: 'Completed',
  });

  useEffect(() => {
    const syncCustomers = () => {
      setCustomers(plotService.getAllCustomers());
      setAllPayments(plotService.getAllPayments());
      setAllPlots(plotService.getAllPlotsLocal());
    };
    window.addEventListener('landos:customers-updated', syncCustomers);
    window.addEventListener('landos:payments-updated', syncCustomers);
    window.addEventListener('landos:plots-updated', syncCustomers);
    window.addEventListener('storage', syncCustomers);

    projectService.getProjects().then((list) => {
      if (Array.isArray(list) && list.length > 0) {
        const merged = [...list];
        projectsData.forEach((p) => {
          if (!merged.some((m) => m.id === p.id)) merged.push(p);
        });
        setProjects(merged);
      }
    }).catch(() => {});

    return () => {
      window.removeEventListener('landos:customers-updated', syncCustomers);
      window.removeEventListener('landos:payments-updated', syncCustomers);
      window.removeEventListener('landos:plots-updated', syncCustomers);
      window.removeEventListener('storage', syncCustomers);
    };
  }, []);

  const filtered = useMemo(() => {
    return customers.filter((c) => {
      const q = search.toLowerCase();
      const matchSearch =
        !q ||
        (c.name || '').toLowerCase().includes(q) ||
        (c.email || '').toLowerCase().includes(q) ||
        (c.phone || '').includes(q);
      if (!matchSearch) return false;
      if (projectFilter === 'ALL') return true;
      const summaryAll = plotService.getCustomerSummary(c, null, allPayments, allPlots);
      return (
        c.projectId === projectFilter ||
        summaryAll.projectIds.includes(projectFilter) ||
        allPayments.some(p => p.customerId === c.id && p.projectId === projectFilter)
      );
    });
  }, [customers, allPayments, allPlots, search, projectFilter]);

  const scopedSummaries = useMemo(() => {
    const scopeId = projectFilter === 'ALL' ? null : projectFilter;
    const map = {};
    filtered.forEach(c => {
      map[c.id] = plotService.getCustomerSummary(c, scopeId, allPayments, allPlots);
    });
    return map;
  }, [filtered, projectFilter, allPayments, allPlots]);

  const totalInvested = filtered.reduce((s, c) => s + (scopedSummaries[c.id]?.paid || 0), 0);
  const totalPlots = filtered.reduce((s, c) => s + (scopedSummaries[c.id]?.plotEntries.length || 0), 0);

  const getProjectName = (pid) => {
    const p = projects.find(x => x.id === pid);
    return p ? p.name : (pid || 'Portfolio Project');
  };

  const handleAddCustomer = (e) => {
    e.preventDefault();
    if (!form.name.trim()) {
      setFormError('Customer name is required.');
      return;
    }
    if (!form.phone.trim()) {
      setFormError('Phone number is required.');
      return;
    }

    plotService.addCustomer({
      name: form.name,
      phone: form.phone,
      email: form.email,
      city: form.city,
      address: form.address || form.city || 'Pune, Maharashtra',
      pan: form.pan || 'PENDING',
      projectId: form.projectId,
      plotNo: form.plotNo,
      initialPayment: form.initialPayment ? Number(form.initialPayment) : 0,
      paymentType: form.paymentType,
      paymentMethod: form.paymentMethod,
      initialPaymentStatus: form.initialPaymentStatus,
    });

    setCustomers(plotService.getAllCustomers());
    setIsAddModalOpen(false);
    setFormError('');
    setForm({
      name: '',
      phone: '',
      email: '',
      city: 'Pune',
      address: '',
      pan: '',
      projectId: projects[0]?.id || 'proj_001',
      plotNo: '',
      initialPayment: '',
      paymentType: 'Token Advance (10%)',
      paymentMethod: 'RTGS / NEFT',
      initialPaymentStatus: 'Completed',
    });
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', animation: 'landos-fade-in 0.2s ease-out' }}>
      
      {/* ── Page Header ── */}
      <div className="page-header-container responsive-stack" style={{
        padding: '16px 20px',
        backgroundColor: 'var(--df-card-bg)',
        border: '1px solid var(--df-card-border)',
        borderRadius: '10px',
        boxShadow: 'var(--df-shadow-xs)',
      }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <h1 style={{ fontSize: '1.4rem', fontWeight: 800, color: 'var(--df-text)', margin: 0, lineHeight: 1.2 }}>
              Customer Registry & Buyers
            </h1>
            <span style={{ fontSize: '0.75rem', fontWeight: 800, padding: '3px 10px', borderRadius: '999px', background: 'var(--df-accent-soft)', color: 'var(--df-accent)', border: '1px solid var(--df-accent-medium)' }}>
              {filtered.length} Registered Buyers
            </span>
          </div>
          <p style={{ fontSize: '12.5px', color: 'var(--df-text-muted)', marginTop: '4px', margin: 0 }}>
            Track property allotments, KYC compliance, customer investments, and contact schedules.
          </p>
        </div>

        <button
          onClick={() => { setFormError(''); setIsAddModalOpen(true); }}
          className="w-full-on-mobile"
          style={{
            display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '8px',
            height: '38px', padding: '0 18px', borderRadius: '8px',
            background: 'var(--df-accent)', color: '#ffffff', border: 'none',
            fontSize: '0.82rem', fontWeight: 700, cursor: 'pointer',
            boxShadow: 'var(--df-shadow-glow)'
          }}
        >
          <UserPlus style={{ width: '15px', height: '15px' }} /> Add Customer
        </button>
      </div>

      {/* ── KPI Counter Cards ── */}
      <div style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
        gap: '12px',
      }}>
        {[
          { label: 'Total Customers', value: filtered.length, color: 'var(--df-text)' },
          { label: 'Total Paid', value: formatCurrency(totalInvested), color: 'var(--df-success)' },
          { label: 'Allotted Plots', value: `${totalPlots} Plots`, color: 'var(--df-accent)' },
          { label: 'KYC Verified', value: '100% Verified', color: '#3b82f6' },
        ].map((k, i) => (
          <div
            key={i}
            style={{
              padding: '14px 18px',
              backgroundColor: 'var(--df-card-bg)',
              border: '1px solid var(--df-card-border)',
              borderRadius: '8px',
              boxShadow: 'var(--df-shadow-xs)'
            }}
          >
            <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', letterSpacing: '0.05em', marginBottom: '6px' }}>
              {k.label}
            </div>
            <div style={{ fontSize: '1.3rem', fontWeight: 800, color: k.color, fontFamily: 'var(--font-mono, monospace)' }}>
              {k.value}
            </div>
          </div>
        ))}
      </div>

      {/* ── Search & Filter Controls ── */}
      <div style={{
        padding: '12px 16px',
        backgroundColor: 'var(--df-card-bg)',
        border: '1px solid var(--df-card-border)',
        borderRadius: '8px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '12px',
        flexWrap: 'wrap'
      }}>
        <div style={{ flex: '1 1 240px', minWidth: '200px', position: 'relative' }}>
          <Search style={{ position: 'absolute', left: '10px', top: '50%', transform: 'translateY(-50%)', width: '14px', height: '14px', color: 'var(--df-text-muted)', pointerEvents: 'none' }} />
          <input
            type="text"
            placeholder="Search by name, email, phone…"
            value={search}
            onChange={e => setSearch(e.target.value)}
            style={{
              width: '100%', height: '36px', padding: '0 12px 0 32px',
              backgroundColor: 'var(--df-input-bg)', border: '1px solid var(--df-border-input)',
              borderRadius: '6px', fontSize: '13px', color: 'var(--df-text)', outline: 'none', boxSizing: 'border-box'
            }}
          />
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <select
            value={projectFilter}
            onChange={e => setProjectFilter(e.target.value)}
            style={{
              height: '36px', padding: '0 12px', fontSize: '12.5px',
              backgroundColor: 'var(--df-input-bg)', border: '1px solid var(--df-border-input)',
              borderRadius: '6px', color: 'var(--df-text)', outline: 'none', cursor: 'pointer'
            }}
          >
            <option value="ALL">All Projects</option>
            {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </div>
      </div>

      {/* ── Customers Table ── */}
      <div style={{
        backgroundColor: 'var(--df-card-bg)',
        border: '1px solid var(--df-card-border)',
        borderRadius: '8px',
        boxShadow: 'var(--df-shadow-xs)',
        overflow: 'hidden'
      }}>
        <div className="table-responsive-container">
          <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left' }}>
            <thead>
              <tr style={{ background: 'var(--df-bg)', borderBottom: '1px solid var(--df-border)' }}>
                {['CUSTOMER', 'CONTACT', 'CITY / ADDRESS', 'ASSIGNED PROJECT & PLOTS', 'TOTAL INVESTED', 'KYC STATUS'].map((h, i) => (
                  <th key={i} style={{ padding: '10px 14px', fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', letterSpacing: '0.04em', textAlign: i === 4 ? 'right' : 'left' }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filtered.map((c) => {
                const summary = scopedSummaries[c.id] || plotService.getCustomerSummary(c, projectFilter === 'ALL' ? null : projectFilter, allPayments, allPlots);
                const projLabel =
                  projectFilter !== 'ALL'
                    ? getProjectName(projectFilter)
                    : summary.projectIds.length > 0
                      ? summary.projectIds.map(pid => getProjectName(pid)).join(' • ')
                      : getProjectName(c.projectId);
                return (
                <tr
                  key={c.id}
                  style={{ borderBottom: '1px solid var(--df-border)', transition: 'background-color 0.15s ease' }}
                  onMouseEnter={e => e.currentTarget.style.backgroundColor = 'var(--df-table-hover)'}
                  onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}
                >
                  <td style={{ padding: '12px 14px' }}>
                    <div style={{ fontWeight: 700, color: 'var(--df-text)', fontSize: '13px' }}>{c.name}</div>
                    <div style={{ fontSize: '11px', color: 'var(--df-text-muted)' }}>PAN: {c.pan || 'PENDING'}</div>
                  </td>
                  <td style={{ padding: '12px 14px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '5px', fontSize: '12px', color: 'var(--df-text-soft)' }}>
                      <Phone style={{ width: '12px', height: '12px', color: 'var(--df-accent)' }} /> {c.phone || '—'}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '5px', fontSize: '11px', color: 'var(--df-text-muted)', marginTop: '2px' }}>
                      <Mail style={{ width: '11px', height: '11px' }} /> {c.email || '—'}
                    </div>
                  </td>
                  <td style={{ padding: '12px 14px', fontSize: '12px', color: 'var(--df-text-soft)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
                      <MapPin style={{ width: '12px', height: '12px', color: '#ef4444' }} /> {c.address || c.city || 'Pune'}
                    </div>
                  </td>
                  <td style={{ padding: '12px 14px' }}>
                    <div style={{ fontSize: '12.5px', fontWeight: 600, color: 'var(--df-text)' }}>{projLabel}</div>
                    <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '4px' }}>
                      {summary.plotEntries.map(({ plotNo: p, projectId: targetProjectId }) => {
                        const plotLabel = p.replace('plot_', 'Plot ');
                        const targetUrl = `/projects/${targetProjectId}/layout?plot=${encodeURIComponent(p.replace(/^plot_/i, ''))}`;
                        const badgeStyle = {
                          fontSize: '10.5px', fontWeight: 800, padding: '1px 6px', borderRadius: '4px',
                          background: 'var(--df-accent-soft)', color: 'var(--df-accent)',
                          textDecoration: 'none', display: 'inline-flex', alignItems: 'center', gap: '3px'
                        };
                        return inRouter ? (
                          <Link key={`${targetProjectId}-${p}`} to={targetUrl} style={badgeStyle} title="Open this plot in Layout Map">
                            {plotLabel} <ArrowUpRight style={{ width: '10px', height: '10px' }} />
                          </Link>
                        ) : (
                          <a key={`${targetProjectId}-${p}`} href={targetUrl} style={badgeStyle} title="Open this plot in Layout Map">
                            {plotLabel} <ArrowUpRight style={{ width: '10px', height: '10px' }} />
                          </a>
                        );
                      })}
                    </div>
                  </td>
                  <td style={{ padding: '12px 14px', textAlign: 'right', fontFamily: 'var(--font-mono)', fontWeight: 800, fontSize: '13.5px', color: 'var(--df-success)' }}>
                    <div>{formatCurrency(summary.paid)}</div>
                    {summary.pending > 0 && (
                      <div style={{ fontSize: '10.5px', color: '#d97706', fontWeight: 700, marginTop: '2px' }}>
                        Due: {formatCurrency(summary.pending)}
                      </div>
                    )}
                  </td>
                  <td style={{ padding: '12px 14px' }}>
                    <span style={{ padding: '3px 8px', borderRadius: '4px', fontSize: '10.5px', fontWeight: 800, textTransform: 'uppercase', background: 'var(--df-success-soft)', color: 'var(--df-success)', border: '1px solid rgba(22,163,74,0.25)' }}>
                      {c.status || 'Active'}
                    </span>
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* ── Add Customer Modal ── */}
      {isAddModalOpen && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999, background: 'rgba(0,0,0,0.65)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '16px', backdropFilter: 'blur(4px)'
        }}>
          <div style={{
            background: 'var(--df-card-bg)', border: '1px solid var(--df-card-border)',
            borderRadius: '10px', width: 'min(520px, 94vw)', maxHeight: '90vh', overflowY: 'auto',
            display: 'flex', flexDirection: 'column', boxShadow: 'var(--df-shadow-xl)',
            animation: 'landos-fade-in 0.2s ease-out'
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '14px 18px', borderBottom: '1px solid var(--df-border)' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <UserPlus style={{ width: '18px', height: '18px', color: 'var(--df-accent)' }} />
                <span style={{ fontSize: '0.92rem', fontWeight: 800, color: 'var(--df-text)' }}>
                  Add New Customer / Buyer
                </span>
              </div>
              <button onClick={() => setIsAddModalOpen(false)} style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--df-text-muted)' }}>
                <X style={{ width: '18px', height: '18px' }} />
              </button>
            </div>

            <form onSubmit={handleAddCustomer} style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
              {formError && (
                <div style={{ fontSize: '0.75rem', color: '#dc2626', background: 'rgba(220,38,38,0.08)', border: '1px solid rgba(220,38,38,0.25)', padding: '6px 10px', borderRadius: '6px' }}>
                  {formError}
                </div>
              )}

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    Full Name *
                  </label>
                  <input
                    type="text"
                    required
                    placeholder="e.g. Rohan Deshpande"
                    value={form.name}
                    onChange={e => setForm({ ...form, name: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    Phone Number *
                  </label>
                  <input
                    type="text"
                    required
                    placeholder="+91 98765 43210"
                    value={form.phone}
                    onChange={e => setForm({ ...form, phone: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    Email
                  </label>
                  <input
                    type="email"
                    placeholder="rohan@email.com"
                    value={form.email}
                    onChange={e => setForm({ ...form, email: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    PAN Number
                  </label>
                  <input
                    type="text"
                    placeholder="ABCDE1234F"
                    value={form.pan}
                    onChange={e => setForm({ ...form, pan: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr', gap: '8px' }}>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    City
                  </label>
                  <input
                    type="text"
                    placeholder="Pune"
                    value={form.city}
                    onChange={e => setForm({ ...form, city: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    Address
                  </label>
                  <input
                    type="text"
                    placeholder="Street, Area, City"
                    value={form.address}
                    onChange={e => setForm({ ...form, address: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: '8px' }}>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    Assigned Project
                  </label>
                  <select
                    value={form.projectId}
                    onChange={e => setForm({ ...form, projectId: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.76rem' }}
                  >
                    {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: '0.66rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                    Plot Number
                  </label>
                  <input
                    type="text"
                    placeholder="e.g. P-01"
                    value={form.plotNo}
                    onChange={e => setForm({ ...form, plotNo: e.target.value })}
                    style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.78rem', boxSizing: 'border-box' }}
                  />
                </div>
              </div>

              <div style={{ padding: '10px', borderRadius: '6px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <div style={{ fontSize: '0.68rem', fontWeight: 800, textTransform: 'uppercase', color: 'var(--df-accent)' }}>
                  Initial Payment / Booking Entry (Optional — syncs directly to Payments)
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                  <div>
                    <label style={{ display: 'block', fontSize: '0.64rem', fontWeight: 700, color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                      Amount (₹)
                    </label>
                    <input
                      type="number"
                      min="0"
                      placeholder="e.g. 500000"
                      value={form.initialPayment}
                      onChange={e => setForm({ ...form, initialPayment: e.target.value })}
                      style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-accent)', fontWeight: 800, fontSize: '0.82rem', boxSizing: 'border-box' }}
                    />
                  </div>
                  <div>
                    <label style={{ display: 'block', fontSize: '0.64rem', fontWeight: 700, color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                      Status
                    </label>
                    <select
                      value={form.initialPaymentStatus}
                      onChange={e => setForm({ ...form, initialPaymentStatus: e.target.value })}
                      style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.76rem' }}
                    >
                      <option value="Completed">Completed (Paid)</option>
                      <option value="Pending">Pending (Due)</option>
                    </select>
                  </div>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                  <div>
                    <label style={{ display: 'block', fontSize: '0.64rem', fontWeight: 700, color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                      Payment Stage
                    </label>
                    <select
                      value={form.paymentType}
                      onChange={e => setForm({ ...form, paymentType: e.target.value })}
                      style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.76rem' }}
                    >
                      <option value="Token Advance (10%)">Token Advance (10%)</option>
                      <option value="Down Payment (50%)">Down Payment (50%)</option>
                      <option value="Agreement Stage (75%)">Agreement Stage (75%)</option>
                      <option value="Full Payment (100%)">Full Payment (100%)</option>
                    </select>
                  </div>
                  <div>
                    <label style={{ display: 'block', fontSize: '0.64rem', fontWeight: 700, color: 'var(--df-text-muted)', marginBottom: '3px' }}>
                      Payment Mode
                    </label>
                    <select
                      value={form.paymentMethod}
                      onChange={e => setForm({ ...form, paymentMethod: e.target.value })}
                      style={{ width: '100%', height: '34px', padding: '0 8px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)', borderRadius: '5px', color: 'var(--df-text)', fontSize: '0.76rem' }}
                    >
                      <option value="RTGS / NEFT">RTGS / NEFT</option>
                      <option value="UPI / Net Banking">UPI / Net Banking</option>
                      <option value="Cheque">Cheque</option>
                      <option value="Demand Draft (DD)">Demand Draft (DD)</option>
                    </select>
                  </div>
                </div>
              </div>

              <div style={{ padding: '12px 0 0 0', borderTop: '1px solid var(--df-border)', display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
                <button
                  type="button"
                  onClick={() => setIsAddModalOpen(false)}
                  style={{ padding: '7px 14px', borderRadius: '5px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', color: 'var(--df-text)', fontWeight: 700, fontSize: '0.75rem', cursor: 'pointer' }}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  style={{ padding: '7px 18px', borderRadius: '5px', background: 'var(--df-accent)', border: 'none', color: '#ffffff', fontWeight: 800, fontSize: '0.76rem', cursor: 'pointer', boxShadow: '0 2px 8px rgba(159,18,57,0.3)' }}
                >
                  Save Customer
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

    </div>
  );
}
