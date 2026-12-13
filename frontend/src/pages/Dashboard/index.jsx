import React, { useState, useEffect, useMemo } from 'react';
import KpiBanner from './components/KpiBanner';
import RevenueChart from './components/RevenueChart';
import PlotDistributionChart from './components/PlotDistributionChart';
import ActiveProjectsTable from './components/ActiveProjectsTable';
import RecentPayments from './components/RecentPayments';
import RecentDocuments from './components/RecentDocuments';
import PlotInventoryOverview from './components/PlotInventoryOverview';
import ActivityTimeline from './components/ActivityTimeline';

import analyticsData from '../../data/analytics.json';
import initialProjects from '../../data/projects.json';
import initialDocuments from '../../data/documents.json';
import plotService from '../../services/plotService';
import projectService from '../../services/projectService';
import useAuth from '../../auth/useAuth';

const getGreeting = () => {
  const h = new Date().getHours();
  return h < 12 ? 'Good Morning' : h < 18 ? 'Good Afternoon' : 'Good Evening';
};

const formattedDate = new Date().toLocaleDateString('en-IN', {
  weekday: 'long', year: 'numeric', month: 'long', day: 'numeric'
});

function loadDocumentsFromVault() {
  try {
    const saved = localStorage.getItem('landos_documents_vault');
    if (saved) {
      const parsed = JSON.parse(saved);
      if (Array.isArray(parsed) && !parsed.some(d => d.id === 'doc_001' || (d.name || '').includes('Rajesh Sharma'))) {
        return parsed;
      }
      localStorage.removeItem('landos_documents_vault');
    }
  } catch (_) {}
  return initialDocuments;
}

export default function Dashboard() {
  const { user } = useAuth();
  const [projectsData, setProjectsData] = useState(initialProjects);
  const [customersData, setCustomersData] = useState(() => plotService.getAllCustomers());
  const [paymentsData, setPaymentsData] = useState(() => plotService.getAllPayments());
  const [documentsData, setDocumentsData] = useState(() => loadDocumentsFromVault());

  useEffect(() => {
    const refreshProjects = () => {
      projectService.getProjects().then((list) => {
        if (Array.isArray(list) && list.length > 0) {
          setProjectsData(list);
        }
      }).catch(() => {});
    };

    const sync = () => {
      setCustomersData(plotService.getAllCustomers());
      setPaymentsData(plotService.getAllPayments());
      setDocumentsData(loadDocumentsFromVault());
      refreshProjects();
    };

    refreshProjects();
    plotService.syncFromBackend().catch(() => {});

    window.addEventListener('landos:customers-updated', sync);
    window.addEventListener('landos:payments-updated', sync);
    window.addEventListener('landos:plots-updated', sync);
    window.addEventListener('landos:projects-updated', sync);
    window.addEventListener('landos:documents-updated', sync);
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener('landos:customers-updated', sync);
      window.removeEventListener('landos:payments-updated', sync);
      window.removeEventListener('landos:plots-updated', sync);
      window.removeEventListener('landos:projects-updated', sync);
      window.removeEventListener('landos:documents-updated', sync);
      window.removeEventListener('storage', sync);
    };
  }, []);

  const liveSummary = useMemo(() => {
    const completedRevenue = paymentsData
      .filter(p => p.status === 'Completed')
      .reduce((s, p) => s + Number(p.amount || 0), 0);
    const pendingAmount = paymentsData
      .filter(p => p.status === 'Pending' || p.status === 'Overdue')
      .reduce((s, p) => s + Number(p.amount || 0), 0);

    const sold = projectsData.reduce((s, p) => s + (p.soldPlots || 0), 0);
    const available = projectsData.reduce((s, p) => s + (p.availablePlots || 0), 0);
    const reserved = projectsData.reduce((s, p) => s + (p.reservedPlots || 0), 0);
    const blocked = projectsData.reduce((s, p) => s + (p.blockedPlots || 0), 0);
    const total = Math.max(
      projectsData.reduce((s, p) => s + (p.totalPlots || 0), 0),
      sold + available + reserved + blocked
    );

    const breakdown = [
      { status: 'Sold', count: sold, percentage: total ? Number(((sold / total) * 100).toFixed(1)) : 0 },
      { status: 'Available', count: available, percentage: total ? Number(((available / total) * 100).toFixed(1)) : 0 },
      { status: 'Reserved', count: reserved, percentage: total ? Number(((reserved / total) * 100).toFixed(1)) : 0 },
      { status: 'Blocked', count: blocked, percentage: total ? Number(((blocked / total) * 100).toFixed(1)) : 0 },
    ].filter(item => item.count > 0);

    return {
      overview: {
        ...analyticsData.overview,
        totalRevenue: completedRevenue,
        pendingPayments: pendingAmount,
      },
      plotBreakdown: breakdown.length > 0 ? breakdown : analyticsData.plotStatusBreakdown,
    };
  }, [projectsData, paymentsData]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', animation: 'landos-fade-in 0.2s ease-out' }}>

      {/* ── Page heading ── */}
      <div className="page-header-container responsive-stack" style={{ marginBottom: '4px' }}>
        <div>
          <h1 style={{
            fontSize: '1.4rem', fontWeight: 700, color: 'var(--df-text)',
            letterSpacing: '-0.02em', margin: 0, lineHeight: 1.2,
            fontFamily: 'var(--font-display)',
          }}>
            {getGreeting()}, {user?.name?.split(' ')[0] || 'Welcome'}
          </h1>
          <p style={{ fontSize: '12.5px', color: 'var(--df-text-muted)', marginTop: '4px' }}>
            {formattedDate} · Portfolio Overview
          </p>
        </div>
        <div className="btn-group-responsive" style={{ display: 'flex', gap: '8px' }}>
          <a href="/projects/new" style={actionBtnStyle('secondary')}>+ New Project</a>
          <a href="/payments" style={actionBtnStyle('primary')}>Record Payment</a>
        </div>
      </div>

      {/* Row 1: KPI Banner */}
      <KpiBanner
        analyticsData={liveSummary}
        projectsData={projectsData}
        customersData={customersData}
        paymentsData={paymentsData}
        documentsData={documentsData}
      />

      {/* Row 2: Revenue Chart (8fr) + Plot Distribution (4fr) */}
      <div className="dashboard-charts-grid">
        <RevenueChart data={analyticsData.monthlyRevenue} />
        <PlotDistributionChart data={liveSummary.plotBreakdown} />
      </div>

      {/* Row 3: Active Projects Table */}
      <ActiveProjectsTable projects={projectsData} />

      {/* Row 4: Recent Payments (1fr) + Recent Documents (1fr) */}
      <div className="dashboard-two-col-grid">
        <RecentPayments payments={paymentsData} customers={customersData} projects={projectsData} />
        <RecentDocuments documents={documentsData} />
      </div>

      {/* Row 5: Plot Inventory Overview (1fr) + Activity Timeline (1fr) */}
      <div className="dashboard-two-col-grid">
        <PlotInventoryOverview projects={projectsData} />
        <ActivityTimeline payments={paymentsData} projects={projectsData} documents={documentsData} />
      </div>

    </div>
  );
}

function actionBtnStyle(variant) {
  const base = {
    display: 'inline-flex', alignItems: 'center', gap: '6px',
    padding: '7px 14px', borderRadius: '6px',
    fontSize: '12.5px', fontWeight: 500, textDecoration: 'none',
    border: '1px solid', cursor: 'pointer', lineHeight: 1,
    transition: 'opacity 0.15s',
  };
  if (variant === 'primary') return {
    ...base,
    backgroundColor: 'var(--df-accent)', color: '#fff',
    borderColor: 'var(--df-accent)',
  };
  return {
    ...base,
    backgroundColor: 'var(--df-card-bg)', color: 'var(--df-text-soft)',
    borderColor: 'var(--df-border)',
  };
}
