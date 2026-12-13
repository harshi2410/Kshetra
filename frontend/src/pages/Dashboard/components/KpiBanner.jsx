import React from 'react';
import { Map, Users, Grid3x3, TrendingUp, Clock, FileText, Percent } from 'lucide-react';

const fmt = (n) => {
  if (n >= 10000000) return `₹${(n / 10000000).toFixed(2)}Cr`;
  if (n >= 100000)   return `₹${(n / 100000).toFixed(1)}L`;
  return `₹${Number(n || 0).toLocaleString('en-IN')}`;
};

export default function KpiBanner({ analyticsData, projectsData, customersData, paymentsData, documentsData }) {
  const overview = analyticsData?.overview || {};

  const totalPlots = (projectsData || []).reduce((s, p) => s + (p.totalPlots || 0), 0);
  const soldPlots  = (projectsData || []).reduce((s, p) => s + (p.soldPlots  || 0), 0);
  const availablePlots = (projectsData || []).reduce(
    (s, p) => s + (p.availablePlots ?? Math.max(0, (p.totalPlots || 0) - (p.soldPlots || 0))),
    0
  );
  const occ = totalPlots > 0 ? ((soldPlots / totalPlots) * 100).toFixed(1) : '0.0';

  const completedTotal = (paymentsData || [])
    .filter(p => p.status === 'Completed')
    .reduce((s, p) => s + Number(p.amount || 0), 0);
  const pendingTotal = (paymentsData || [])
    .filter(p => p.status === 'Pending' || p.status === 'Overdue')
    .reduce((s, p) => s + Number(p.amount || 0), 0);

  const revenueVal = paymentsData ? completedTotal : (overview.totalRevenue || 0);
  const pendingVal = paymentsData ? pendingTotal : (overview.pendingPayments || 0);

  const kpis = [
    { label: 'Projects',        value: projectsData?.length || 0,       icon: Map,        trend: 'Active sites',    up: true  },
    { label: 'Customers',       value: customersData?.length || 0,      icon: Users,      trend: 'Verified buyers', up: true  },
    { label: 'Plots Sold',      value: `${soldPlots}/${totalPlots}`,    icon: Grid3x3,    trend: `${occ}% sold`,    up: true  },
    { label: 'Collected',       value: fmt(revenueVal),                 icon: TrendingUp, trend: 'Realized inflows',up: true  },
    { label: 'Pending',         value: fmt(pendingVal),                 icon: Clock,      trend: 'Due milestones',  up: false },
    { label: 'Documents',       value: documentsData?.length || 0,      icon: FileText,   trend: 'In vault',        up: true  },
    { label: 'Available Plots', value: availablePlots,                  icon: Grid3x3,    trend: 'Ready for sale',  up: true  },
    { label: 'Occupancy',       value: `${occ}%`,                       icon: Percent,    trend: 'Portfolio rate',  up: true  },
  ];

  return (
    <div className="kpi-banner-grid">
      {kpis.map((k, i) => {
        const Icon = k.icon;
        return (
          <div key={i} className="kpi-item">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '4px' }}>
              <span style={{
                fontSize: '0.6rem', fontWeight: 600,
                textTransform: 'uppercase', letterSpacing: '0.06em',
                color: 'var(--df-text-muted)', whiteSpace: 'nowrap',
              }}>
                {k.label}
              </span>
              <Icon style={{ width: '11px', height: '11px', color: 'var(--df-text-muted)', flexShrink: 0 }} />
            </div>

            <div style={{
              fontSize: '1.1rem', fontWeight: 800,
              color: 'var(--df-text)', fontFamily: 'var(--font-mono, monospace)',
              lineHeight: 1.1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
            }}>
              {k.value}
            </div>

            <div style={{
              fontSize: '0.6rem', fontWeight: 600,
              color: k.up ? 'var(--df-success)' : 'var(--color-warning, #d97706)',
              whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
            }}>
              {k.trend}
            </div>
          </div>
        );
      })}
    </div>
  );
}
