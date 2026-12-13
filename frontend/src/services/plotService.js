import initialPlots from '../data/plots.json';
import initialCustomers from '../data/customers.json';
import initialBrokers from '../data/brokers.json';
import initialPayments from '../data/payments.json';
import projectService from './projectService';
import { getAuthApiBaseCandidates } from '../auth/googleAuth';

const PLOTS_KEY = 'landos_plots_data';
const CUSTOMERS_KEY = 'landos_customers_data';
const BROKERS_KEY = 'landos_brokers_data';
const PAYMENTS_KEY = 'landos_payments_vault';

let cachedCrmBase = null;
let activeSyncPromise = null;

async function crmRequest(path, options = {}) {
  const candidates = getAuthApiBaseCandidates();
  const ordered = cachedCrmBase
    ? [cachedCrmBase, ...candidates.filter(c => c !== cachedCrmBase)]
    : candidates;

  for (const base of ordered) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 8000);
      const res = await fetch(`${base}/crm${path}`, {
        ...options,
        headers: {
          'Content-Type': 'application/json',
          ...(options.headers || {}),
        },
        signal: controller.signal,
      });
      clearTimeout(timer);
      if (res.ok) {
        cachedCrmBase = base;
        return await res.json();
      }
    } catch (_) {
      // Try next candidate or stay silent when offline / static host
    }
  }
  return null;
}

function pushCustomerToBackend(customer) {
  if (!customer?.id || typeof fetch === 'undefined') return;
  void crmRequest('/customers', { method: 'POST', body: JSON.stringify(customer) });
}

function pushPaymentToBackend(payment) {
  if (!payment?.id || typeof fetch === 'undefined') return;
  void crmRequest('/payments', { method: 'POST', body: JSON.stringify(payment) });
}

function pushBrokerToBackend(broker) {
  if (!broker?.id || typeof fetch === 'undefined') return;
  void crmRequest('/brokers', { method: 'POST', body: JSON.stringify(broker) });
}

function deleteAutoSalePaymentFromBackend(projectId, plotNo) {
  if (!projectId || !plotNo || typeof fetch === 'undefined') return;
  void crmRequest(`/payments/by-plot/${encodeURIComponent(projectId)}/${encodeURIComponent(plotNo)}`, {
    method: 'DELETE',
  });
}

export function normalizePlot(raw, projectId = '') {
  let geoProps = {};
  if (raw.polygonGeojson) {
    try {
      const parsed = typeof raw.polygonGeojson === 'string' ? JSON.parse(raw.polygonGeojson) : raw.polygonGeojson;
      geoProps = parsed.properties || {};
    } catch (e) {}
  }

  const plotNo = raw.plotNumber || raw.plotNo || geoProps.plotNumber || raw.plotId || 'P-00';
  const areaSqft = Number(raw.calculatedAreaSqFt ?? geoProps.areaSqft ?? raw.areaSqft ?? raw.area ?? 0);
  const areaSqm = Number(geoProps.areaSqm ?? raw.areaSqm ?? (areaSqft > 0 ? (areaSqft * 0.092903).toFixed(1) : 0));
  const facing = (raw.facingDirection || geoProps.facing || raw.facing || 'NORTH').toUpperCase();

  // Dimensions
  let dimensions = geoProps.dimensions || raw.dimensionsDisplay || raw.dimensions || '';
  if (!dimensions && raw.notes) {
    const firstPart = raw.notes.split(',')[0].trim();
    if (firstPart.includes('FT') || firstPart.includes('×') || firstPart.includes('x')) {
      dimensions = firstPart;
    }
  }
  if (!dimensions && (raw.widthFt || raw.depthFt)) {
    dimensions = `${raw.widthFt || 30} × ${raw.depthFt || 40} FT`;
  }
  if (!dimensions) {
    dimensions = 'Standard 30×40 FT';
  }

  const isCorner = Boolean(geoProps.isCorner ?? raw.isCorner ?? false);

  // Road Name
  let roadName = geoProps.roadName || raw.roadName || '';
  if (!roadName && raw.notes && raw.notes.includes(',')) {
    roadName = raw.notes.split(',').slice(1).join(',').trim();
  }
  if (!roadName) {
    roadName = 'Main Avenue (9.0M ROW)';
  }

  const price = Number(raw.basePrice ?? raw.estimatedPrice ?? raw.price ?? (areaSqft > 0 ? areaSqft * 2500 : 0));

  const rawStatus = (raw.status || 'AVAILABLE').toUpperCase();
  const status = rawStatus === 'AVAILABLE' ? 'Available'
               : rawStatus === 'RESERVED' ? 'Reserved'
               : rawStatus === 'SOLD' ? 'Sold'
               : rawStatus === 'BLOCKED' ? 'Blocked'
               : 'Available';

  const isSoldOrReserved = status === 'Sold' || status === 'Reserved';
  const allCustomers = loadCustomers();

  let matchedCustomer = null;
  if (raw.customerId) {
    matchedCustomer = allCustomers.find(c => c.id === raw.customerId);
  }
  if (!matchedCustomer && plotNo) {
    matchedCustomer = allCustomers.find(c => Array.isArray(c.assignedPlots) && c.assignedPlots.some(p => p.toUpperCase() === plotNo.toUpperCase() || p.toUpperCase() === raw.id?.toUpperCase()));
  }
  if (!matchedCustomer && isSoldOrReserved && allCustomers.length > 0) {
    // Deterministic lookup so sold plots always have complete buyer dossier
    const numericPart = parseInt(plotNo.replace(/\D/g, ''), 10) || 1;
    matchedCustomer = allCustomers[(numericPart - 1) % allCustomers.length];
  }

  const customerId = raw.customerId || matchedCustomer?.id || null;
    const customerName = raw.customerName || raw.activeBooking?.customerName || matchedCustomer?.name || '';
  const customerPhone = raw.customerPhone || raw.activeBooking?.customerPhone || matchedCustomer?.phone || '';
  const customerEmail = raw.customerEmail || raw.activeBooking?.customerEmail || matchedCustomer?.email || '';
  const customerAddress = matchedCustomer?.address || '';
  const customerCity = matchedCustomer?.city || 'Pune';
  const customerPan = matchedCustomer?.pan || '';
  const customerAadhar = matchedCustomer?.aadhar || '';
  const agreementStatus = matchedCustomer?.agreementStatus || (status === 'Sold' ? 'Registered Sale Deed' : 'Token Recd & Verified');
  const paymentStatus = matchedCustomer?.paymentStatus || (status === 'Sold' ? '100% Completed' : 'Token Advance Paid');
  const bookingDate = matchedCustomer?.bookingDate || '';

  return {
    id: raw.id || raw.plotId || `plot-${plotNo}`,
    plotId: raw.plotId || raw.id,
    plotNo,
    plotNumber: plotNo,
    area: Math.round(areaSqft),
    areaSqft: Number(areaSqft.toFixed(1)),
    areaSqm: Number(areaSqm.toFixed(1)),
    facing,
    dimensions,
    isCorner,
    roadName,
    price: Math.round(price),
    basePrice: price,
    ratePerSqft: areaSqft > 0 ? Math.round(price / areaSqft) : 0,
    status,
    rawStatus,
    customerId,
    customerName,
    customerPhone,
    customerEmail,
    customerAddress,
    customerCity,
    customerPan,
    customerAadhar,
    agreementStatus,
    paymentStatus,
    bookingDate,
    brokerId: raw.brokerId || null,
    notes: raw.notes || '',
    projectId: raw.projectId || projectId,
    activeBooking: raw.activeBooking || null,
  };
}

function loadPlots() {
  try {
    const saved = localStorage.getItem(PLOTS_KEY);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (
        Array.isArray(parsed) &&
        !parsed.some(p => p.id === 'plt_001_A01' || p.customerId === 'cust_001' || p.brokerId === 'brok_001')
      ) {
        return parsed;
      }
      localStorage.removeItem(PLOTS_KEY);
    }
  } catch (e) {}
  return initialPlots;
}

function savePlots(plots) {
  try {
    localStorage.setItem(PLOTS_KEY, JSON.stringify(plots));
  } catch (e) {}
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('landos:plots-updated', { detail: plots }));
  }
}

function loadCustomers() {
  try {
    const saved = localStorage.getItem(CUSTOMERS_KEY);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (
        Array.isArray(parsed) &&
        !parsed.some(c => c.id === 'cust_001' || c.name === 'Rajesh Sharma' || c.name === 'Ananya Joshi' || c.name === 'Meera Patil')
      ) {
        return parsed;
      }
      localStorage.removeItem(CUSTOMERS_KEY);
    }
  } catch (e) {}
  return initialCustomers;
}

function saveCustomers(customers) {
  try {
    localStorage.setItem(CUSTOMERS_KEY, JSON.stringify(customers));
  } catch (e) {}
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('landos:customers-updated', { detail: customers }));
  }
}

function loadPayments() {
  try {
    const saved = localStorage.getItem(PAYMENTS_KEY);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (
        Array.isArray(parsed) &&
        !parsed.some(p => p.id === 'pay_001' || (p.receipt || '').startsWith('REC-2024-') || p.customerName === 'Meera Patil')
      ) {
        return parsed;
      }
      localStorage.removeItem(PAYMENTS_KEY);
    }
  } catch (e) {}
  return initialPayments;
}

function savePayments(payments) {
  try {
    localStorage.setItem(PAYMENTS_KEY, JSON.stringify(payments));
  } catch (e) {}
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('landos:payments-updated', { detail: payments }));
  }
}

function loadBrokers() {
  try {
    const saved = localStorage.getItem(BROKERS_KEY);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (
        Array.isArray(parsed) &&
        !parsed.some(b => b.id === 'brok_001' || b.name === 'Suresh Realtors' || b.name === 'Mobile Sync Realty')
      ) {
        return parsed;
      }
      localStorage.removeItem(BROKERS_KEY);
    }
  } catch (e) {}
  return initialBrokers;
}

function saveBrokers(brokers) {
  try {
    localStorage.setItem(BROKERS_KEY, JSON.stringify(brokers));
  } catch (e) {}
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('landos:brokers-updated', { detail: brokers }));
  }
}

export const plotService = {
  /** Hydrate local CRM state from backend database for cross-device laptop/mobile sync */
  async syncFromBackend(force = false) {
    if (typeof fetch === 'undefined') return null;
    if (activeSyncPromise && !force) return activeSyncPromise;

    activeSyncPromise = (async () => {
      const data = await crmRequest('/state');
      if (!data) return null;

      const mergeById = (serverList, localList) => {
        const serverMap = new Map((Array.isArray(serverList) ? serverList : []).map(item => [item.id, item]));
        const result = [...serverMap.values()];
        (Array.isArray(localList) ? localList : []).forEach(item => {
          if (item?.id && !serverMap.has(item.id)) {
            result.push(item);
          }
        });
        return result;
      };

      if (Array.isArray(data.customers) && data.customers.length > 0) {
        saveCustomers(mergeById(data.customers, loadCustomers()));
      }
      if (Array.isArray(data.payments) && data.payments.length > 0) {
        savePayments(mergeById(data.payments, loadPayments()));
      }
      if (Array.isArray(data.brokers) && data.brokers.length > 0) {
        saveBrokers(mergeById(data.brokers, loadBrokers()));
      }
      return data;
    })();

    try {
      return await activeSyncPromise;
    } finally {
      activeSyncPromise = null;
    }
  },
  /** GET all plots for a project (merging local CRM/sale overrides cleanly) */
  async getPlotsByProject(projectId) {
    if (!projectId) return [];

    const localForProject = loadPlots().filter(p => !p.projectId || p.projectId === projectId);
    const mergeWithLocal = (rawList) => {
      const matchedLocalIds = new Set();
      const merged = rawList.map(raw => {
        const rawNo = (raw.plotNumber || raw.plotNo || '').toString().trim().toUpperCase();
        const rawId = (raw.id || raw.plotId || '').toString().trim().toUpperCase();
        const override = localForProject.find(lp => {
          const lId = (lp.id || lp.plotId || '').toString().trim().toUpperCase();
          const lNo = (lp.plotNo || lp.plotNumber || '').toString().trim().toUpperCase();
          return (rawId && lId && rawId === lId) || (rawNo && lNo && rawNo === lNo);
        });
        if (override?.id) matchedLocalIds.add(override.id);
        return normalizePlot(override ? { ...raw, ...override } : raw, projectId);
      });
      const unmatchedLocal = localForProject.filter(lp => {
        if (lp.id && matchedLocalIds.has(lp.id)) return false;
        const lNo = (lp.plotNo || lp.plotNumber || '').toString().trim().toUpperCase();
        return !merged.some(m => (m.plotNo || m.plotNumber || '').toString().trim().toUpperCase() === lNo);
      });
      return [...merged, ...unmatchedLocal.map(lp => normalizePlot(lp, projectId))];
    };

    try {
      // 1. Try Backend DB project_plots
      const backendPlots = await projectService.getProjectPlots(projectId);
      if (backendPlots && Array.isArray(backendPlots) && backendPlots.length > 0) {
        return mergeWithLocal(backendPlots);
      }

      // 2. Check layout variants model if project_plots not yet populated
      const variants = await projectService.getProjectVariants(projectId);
      if (variants && variants.length > 0) {
        const activeVar = variants.find(v => v.isSelected) || variants[0];
        const model = await projectService.getVariantModel(projectId, activeVar.id);
        if (model && model.plots && model.plots.length > 0) {
          return mergeWithLocal(model.plots.map(p => ({ ...p, projectId })));
        }
      }
    } catch (err) {
      console.warn('Backend plot fetch warning:', err);
    }

    // 3. Fallback to localStorage / initialPlots
    return loadPlots().filter(p => p.projectId === projectId).map(p => normalizePlot(p, projectId));
  },

  /** GET single plot by id */
  async getPlotById(plotId) {
    const plots = loadPlots();
    const plot = plots.find(p => p.id === plotId);
    if (plot) return normalizePlot(plot);
    return null;
  },

  /** UPDATE a plot (status, price, customerId, brokerId, notes, customerName, customerPhone, customerEmail) */
  async updatePlot(plotId, updates, projectId = null) {
    const plots = loadPlots();
    const matchesProject = (p) => !projectId || !p.projectId || p.projectId === projectId;
    const existingIdx = plots.findIndex(p =>
      matchesProject(p) &&
      (p.id === plotId ||
        p.plotNo === plotId ||
        p.plotNumber === plotId ||
        (updates.plotNo && (p.plotNo === updates.plotNo || p.plotNumber === updates.plotNo)))
    );
    const existingPlot = existingIdx !== -1 ? plots[existingIdx] : null;
    const plotRef = updates.plotNo || updates.plotNumber || existingPlot?.plotNo || existingPlot?.plotNumber || plotId;
    const resolvedProjectId = projectId || existingPlot?.projectId || 'proj_001';

    // Resolve customer: by name or by ID
    if (updates.customerName && updates.customerName.trim()) {
      let cust = this.getAllCustomers().find(c =>
        (updates.customerId && c.id === updates.customerId) ||
        c.name.toLowerCase() === updates.customerName.trim().toLowerCase()
      );
      if (!cust) {
        cust = this.addCustomer({
          name: updates.customerName.trim(),
          phone: updates.customerPhone || '',
          email: updates.customerEmail || '',
          city: updates.customerCity || 'Pune',
          address: updates.customerAddress || '',
          projectId: resolvedProjectId,
          plotNo: plotRef,
        });
      }
      updates.customerId = cust.id;
      updates.customerName = cust.name;
    } else if (updates.customerId) {
      const cust = this.getAllCustomers().find(c => c.id === updates.customerId);
      if (cust) {
        updates.customerName = cust.name;
      }
    }

    if (updates.brokerId && !updates.brokerName) {
      const brok = this.getAllBrokers().find(b => b.id === updates.brokerId);
      if (brok) updates.brokerName = brok.name;
    }

    const nextStatusPre = (updates.status || existingPlot?.status || '').toString().trim().toUpperCase();
    const cleanedUpdates =
      nextStatusPre === 'AVAILABLE'
        ? {
            ...updates,
            customerId: null,
            customerName: null,
            customerPhone: null,
            customerEmail: null,
            customerAddress: null,
            brokerId: null,
            brokerName: null,
            agreementStatus: null,
            paymentStatus: null,
            bookingDate: null,
          }
        : updates;

    if (projectId) {
      try {
        await projectService.updatePlotStatus(projectId, plotId, {
          status: cleanedUpdates.status ? cleanedUpdates.status.toUpperCase() : undefined,
          basePrice: cleanedUpdates.price !== undefined ? Number(cleanedUpdates.price) : undefined,
          customerId: cleanedUpdates.customerId || null,
          customerName: cleanedUpdates.customerName || null,
          customerPhone: cleanedUpdates.customerPhone || null,
          customerEmail: cleanedUpdates.customerEmail || null,
          notes: cleanedUpdates.notes,
        });
      } catch (err) {
        console.warn('Backend plot status update warning:', err);
      }
    }

    let savedEntry;
    if (existingIdx !== -1) {
      plots[existingIdx] = { ...plots[existingIdx], ...cleanedUpdates };
      savePlots(plots);
      savedEntry = plots[existingIdx];
    } else {
      savedEntry = {
        id: plotId,
        plotNo: plotRef,
        plotNumber: plotRef,
        projectId: resolvedProjectId,
        ...cleanedUpdates
      };
      plots.push(savedEntry);
      savePlots(plots);
    }

    // Automatically record/sync payment entry when a plot is Sold or Reserved
    const nextStatusUpper = (savedEntry.status || '').toString().trim().toUpperCase();
    if (nextStatusUpper === 'SOLD' || nextStatusUpper === 'BOOKED' || nextStatusUpper === 'RESERVED') {
      const finalCustomerId = savedEntry.customerId;
      const finalCustomerName = savedEntry.customerName || (finalCustomerId ? this.getCustomerName(finalCustomerId) : '');
      const salePrice = Number(savedEntry.price ?? existingPlot?.price ?? 2500000);
      const isReserved = nextStatusUpper === 'RESERVED';
      const payStatus = isReserved ? 'Pending' : 'Completed';
      const payType = isReserved ? 'Booking Token Advance' : 'Full Payment (100%)';

      if (salePrice > 0 && (finalCustomerId || finalCustomerName)) {
        const payments = loadPayments();
        const matchPayIdx = payments.findIndex(p =>
          p.autoFromPlotSale &&
          p.projectId === resolvedProjectId &&
          (p.plotNo || p.plotId || '').toUpperCase() === String(plotRef).toUpperCase()
        );

        if (matchPayIdx !== -1) {
          const prevPay = payments[matchPayIdx];
          const prevCustomerId = prevPay.customerId;
          const prevCompletedAmt = prevPay.status === 'Completed' ? Number(prevPay.amount || 0) : 0;
          const nextCompletedAmt = payStatus === 'Completed' ? salePrice : 0;
          const sameCustomer = !finalCustomerId || prevCustomerId === finalCustomerId;
          const deltaInvested = sameCustomer ? (nextCompletedAmt - prevCompletedAmt) : 0;

          const updatedPay = {
            ...prevPay,
            customerId: finalCustomerId || prevPay.customerId,
            customerName: finalCustomerName || prevPay.customerName,
            plotId: plotRef,
            plotNo: plotRef,
            amount: salePrice,
            type: payType,
            status: payStatus,
            brokerId: savedEntry.brokerId || prevPay.brokerId || null,
            brokerName: savedEntry.brokerName || prevPay.brokerName || null,
            paidDate: payStatus === 'Completed' ? (prevPay.paidDate || new Date().toISOString().split('T')[0]) : null,
            notes: savedEntry.notes || prevPay.notes,
          };
          payments[matchPayIdx] = updatedPay;
          savePayments(payments);
          pushPaymentToBackend(updatedPay);

          if (!sameCustomer) {
            const custs = loadCustomers();
            saveCustomers(
              custs.map(c => {
                if (c.id === prevCustomerId) {
                  return {
                    ...c,
                    assignedPlots: Array.isArray(c.assignedPlots)
                      ? c.assignedPlots.filter(p => p.toUpperCase() !== String(plotRef).toUpperCase())
                      : [],
                    totalInvested: Math.max(0, Number(c.totalInvested || 0) - prevCompletedAmt),
                  };
                }
                if (c.id === finalCustomerId) {
                  return {
                    ...c,
                    totalInvested: Number(c.totalInvested || 0) + nextCompletedAmt,
                  };
                }
                return c;
              })
            );
          } else if (deltaInvested !== 0 && finalCustomerId) {
            const custs = loadCustomers();
            saveCustomers(
              custs.map(c =>
                c.id === finalCustomerId
                  ? { ...c, totalInvested: Math.max(0, Number(c.totalInvested || 0) + deltaInvested) }
                  : c
              )
            );
          }
        } else {
          this.addPayment({
            customerId: finalCustomerId,
            customerName: finalCustomerName,
            projectId: resolvedProjectId,
            plotId: plotRef,
            plotNo: plotRef,
            amount: salePrice,
            type: payType,
            method: 'RTGS / NEFT',
            status: payStatus,
            brokerId: savedEntry.brokerId || null,
            brokerName: savedEntry.brokerName || null,
            sourcePlotId: plotId,
            autoFromPlotSale: true,
            notes: savedEntry.notes || `Plot ${plotRef} ${isReserved ? 'reservation' : 'sale'}${savedEntry.brokerName ? ` via ${savedEntry.brokerName}` : ''}`,
          });
        }
      }

      // Sync customer record (assignedPlots, projectId, agreement/payment status, broker)
      if (finalCustomerId || finalCustomerName) {
        const custs = loadCustomers();
        const targetCust = custs.find(c =>
          (finalCustomerId && c.id === finalCustomerId) ||
          (finalCustomerName && c.name.toLowerCase() === finalCustomerName.toLowerCase())
        );
        if (targetCust) {
          const existingAssigned = Array.isArray(targetCust.assignedPlots) ? targetCust.assignedPlots : [];
          const hasPlot = existingAssigned.some(p => p.toUpperCase() === String(plotRef).toUpperCase());
          const nextAssigned = hasPlot ? existingAssigned : [...existingAssigned, plotRef];
          const nextPlotProjects = { ...(targetCust.plotProjects || {}), [plotRef]: resolvedProjectId };
          const updatedCusts = custs.map(c =>
            c.id === targetCust.id
              ? {
                  ...c,
                  projectId: c.projectId || resolvedProjectId,
                  assignedPlots: nextAssigned,
                  plotProjects: nextPlotProjects,
                  brokerId: savedEntry.brokerId || c.brokerId || null,
                  brokerName: savedEntry.brokerName || c.brokerName || null,
                  agreementStatus: savedEntry.agreementStatus || (isReserved ? 'Token Recd & Verified' : 'Registered Sale Deed'),
                  paymentStatus: savedEntry.paymentStatus || (isReserved ? 'Token Advance Paid' : '100% Completed'),
                  bookingDate: savedEntry.bookingDate || c.bookingDate || new Date().toISOString().split('T')[0],
                }
              : c
          );
          saveCustomers(updatedCusts);
          const syncedCust = updatedCusts.find(c => c.id === targetCust.id);
          if (syncedCust) pushCustomerToBackend(syncedCust);
        }
      }
    } else if (nextStatusUpper === 'AVAILABLE') {
      const payments = loadPayments();
      const targetRef = String(plotRef).toUpperCase();
      let reversedAmount = 0;
      let reversedCustId = existingPlot?.customerId || updates.customerId || null;
      const keptPayments = payments.filter(p => {
        const matchesAutoSale =
          p.autoFromPlotSale &&
          p.projectId === resolvedProjectId &&
          (p.plotNo || p.plotId || '').toUpperCase() === targetRef;
        if (matchesAutoSale) {
          if (!reversedCustId && p.customerId) reversedCustId = p.customerId;
          if (p.status === 'Completed') reversedAmount += Number(p.amount || 0);
          return false;
        }
        return true;
      });
      if (keptPayments.length !== payments.length) {
        savePayments(keptPayments);
      }
      deleteAutoSalePaymentFromBackend(resolvedProjectId, plotRef);

      if (reversedCustId) {
        const custs = loadCustomers();
        const updatedCusts = custs.map(c => {
          if (c.id !== reversedCustId) return c;
          const nextPlots = Array.isArray(c.assignedPlots)
            ? c.assignedPlots.filter(p => p.toUpperCase() !== targetRef)
            : [];
          const nextProjMap = { ...(c.plotProjects || {}) };
          Object.keys(nextProjMap).forEach(k => {
            if (k.toUpperCase() === targetRef && (!nextProjMap[k] || nextProjMap[k] === resolvedProjectId)) {
              delete nextProjMap[k];
            }
          });
          return {
            ...c,
            assignedPlots: nextPlots,
            plotProjects: nextProjMap,
            totalInvested: Math.max(0, Number(c.totalInvested || 0) - reversedAmount),
          };
        });
        saveCustomers(updatedCusts);
        const syncedReversed = updatedCusts.find(c => c.id === reversedCustId);
        if (syncedReversed) pushCustomerToBackend(syncedReversed);
      }
    }

    return normalizePlot(savedEntry, resolvedProjectId);
  },

  /** GET plot count stats for a project */
  async getProjectStats(projectId) {
    const plots = await this.getPlotsByProject(projectId);
    const totalSqft = plots.reduce((s, p) => s + (p.areaSqft || p.area || 0), 0);
    const totalSqm = plots.reduce((s, p) => s + (p.areaSqm || 0), 0);
    const totalValue = plots.reduce((s, p) => s + (p.price || 0), 0);

    return {
      total:     plots.length,
      sold:      plots.filter(p => p.status === 'Sold').length,
      reserved:  plots.filter(p => p.status === 'Reserved').length,
      available: plots.filter(p => p.status === 'Available').length,
      blocked:   plots.filter(p => p.status === 'Blocked').length,
      revenue:   plots.filter(p => p.status === 'Sold').reduce((s, p) => s + (p.price || 0), 0),
      totalValue,
      totalSqft,
      totalSqm: totalSqm || Number((totalSqft * 0.092903).toFixed(1)),
      avgSqft: plots.length > 0 ? Math.round(totalSqft / plots.length) : 0,
      cornerPlots: plots.filter(p => p.isCorner).length,
    };
  },

  /** Lookup helpers */
  getCustomerName(customerId) {
    if (!customerId) return null;
    return loadCustomers().find(c => c.id === customerId)?.name || customerId;
  },

  getBrokerName(brokerId) {
    if (!brokerId) return null;
    return loadBrokers().find(b => b.id === brokerId)?.name || brokerId;
  },

  getAllCustomers() {
    return loadCustomers();
  },

  getAllPayments() {
    return loadPayments();
  },

  savePayments(payments) {
    savePayments(payments);
    return payments;
  },

  getAllBrokers() {
    return loadBrokers();
  },

  getAllPlotsLocal() {
    return loadPlots();
  },

  /**
   * Single unified summary of a customer's plots, projects, paid/pending inflows,
   * and seller/broker—either across all projects (scopeProjectId = null/'ALL')
   * or strictly scoped inside one project.
   */
  getCustomerSummary(customer, scopeProjectId = null, preloadedPayments = null, preloadedPlots = null) {
    if (!customer) {
      return { plotEntries: [], plotLabels: [], projectIds: [], paid: 0, pending: 0, brokerName: 'Direct' };
    }
    const isScoped = Boolean(scopeProjectId && scopeProjectId !== 'ALL');
    const paymentsList = Array.isArray(preloadedPayments) ? preloadedPayments : loadPayments();
    const plotsList = Array.isArray(preloadedPlots) ? preloadedPlots : loadPlots();
    const entryMap = new Map();

    const addEntry = (plotNoRaw, projIdRaw) => {
      const plotNo = String(plotNoRaw || '').trim();
      if (!plotNo) return;
      const projId = projIdRaw || customer.projectId || 'proj_001';
      if (isScoped && projId !== scopeProjectId) return;
      const key = `${projId}::${plotNo.toUpperCase()}`;
      if (!entryMap.has(key)) {
        entryMap.set(key, { plotNo, projectId: projId });
      }
    };

    if (Array.isArray(customer.assignedPlots)) {
      customer.assignedPlots.forEach(pl => {
        const mappedProj = customer.plotProjects?.[pl] || customer.projectId || 'proj_001';
        addEntry(pl, mappedProj);
      });
    }

    plotsList
      .filter(pl => pl.customerId === customer.id)
      .forEach(pl => addEntry(pl.plotNo || pl.plotNumber, pl.projectId || scopeProjectId || customer.projectId));

    const custPaymentsAll = paymentsList.filter(p => p.customerId === customer.id);
    custPaymentsAll.forEach(p => {
      const pl = p.plotNo || p.plotId;
      if (pl) addEntry(pl, p.projectId || customer.projectId);
    });

    const scopedPayments = isScoped
      ? custPaymentsAll.filter(p => p.projectId === scopeProjectId)
      : custPaymentsAll;

    const paidFromPayments = scopedPayments
      .filter(p => p.status === 'Completed')
      .reduce((s, p) => s + Number(p.amount || 0), 0);
    const pendingFromPayments = scopedPayments
      .filter(p => p.status === 'Pending')
      .reduce((s, p) => s + Number(p.amount || 0), 0);

    const paid = scopedPayments.length > 0
      ? paidFromPayments
      : (!isScoped || scopeProjectId === customer.projectId ? Number(customer.totalInvested || 0) : 0);

    const plotEntries = Array.from(entryMap.values());
    const projectIds = [...new Set([
      ...plotEntries.map(e => e.projectId),
      ...(!isScoped && customer.projectId ? [customer.projectId] : []),
    ].filter(Boolean))];

    const scopedPlots = plotsList.filter(
      pl => pl.customerId === customer.id && (!isScoped || pl.projectId === scopeProjectId)
    );
    const plotWithBroker = scopedPlots.find(pl => pl.brokerName || pl.brokerId);
    const payWithBroker = scopedPayments.find(p => p.brokerName || p.brokerId);
    const brokerName =
      plotWithBroker?.brokerName ||
      (plotWithBroker?.brokerId ? this.getBrokerName(plotWithBroker.brokerId) : null) ||
      payWithBroker?.brokerName ||
      (payWithBroker?.brokerId ? this.getBrokerName(payWithBroker.brokerId) : null) ||
      (!isScoped || customer.projectId === scopeProjectId
        ? (customer.brokerName || (customer.brokerId ? this.getBrokerName(customer.brokerId) : null))
        : null) ||
      'Direct';

    return {
      plotEntries,
      plotLabels: plotEntries.map(e => e.plotNo),
      projectIds,
      paid,
      pending: pendingFromPayments,
      brokerName,
    };
  },

  /** ADD a new payment transaction and sync customer investment totals */
  addPayment(paymentData) {
    const payments = loadPayments();
    const customers = loadCustomers();
    const matchedCustomer = customers.find(c => c.id === paymentData.customerId);
    const amount = Number(paymentData.amount || 0);
    const receiptNo =
      paymentData.receipt ||
      `REC-${new Date().getFullYear()}-${String(payments.length + 1).padStart(3, '0')}`;
    const today = new Date().toISOString().split('T')[0];

    const newPayment = {
      id: paymentData.id || `pay_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      customerId: paymentData.customerId || matchedCustomer?.id || 'cust_001',
      customerName:
        paymentData.customerName ||
        matchedCustomer?.name ||
        'Customer',
      projectId: paymentData.projectId || matchedCustomer?.projectId || 'proj_001',
      plotId: paymentData.plotId || paymentData.plotNo || 'P-01',
      plotNo: paymentData.plotNo || paymentData.plotId || 'P-01',
      amount,
      type: paymentData.type || 'Token Advance (10%)',
      method: paymentData.method || 'RTGS / NEFT',
      status: paymentData.status || 'Completed',
      dueDate: paymentData.dueDate || today,
      paidDate:
        (paymentData.status || 'Completed') === 'Completed'
          ? (paymentData.paidDate || today)
          : null,
      receipt: receiptNo,
      transactionRef:
        paymentData.transactionRef || `TXN${Date.now().toString().slice(-8)}`,
      brokerId: paymentData.brokerId || null,
      brokerName: paymentData.brokerName || null,
      sourcePlotId: paymentData.sourcePlotId || null,
      autoFromPlotSale: Boolean(paymentData.autoFromPlotSale),
      bankName: paymentData.bankName || 'HDFC Bank',
      notes: paymentData.notes || '',
      createdAt: new Date().toISOString(),
    };

    const updatedPayments = [newPayment, ...payments];
    savePayments(updatedPayments);
    pushPaymentToBackend(newPayment);

    // Keep customer's totalInvested, assignedPlots, and plotProjects in sync
    if (matchedCustomer) {
      const plotLabel = newPayment.plotId;
      const existingPlots = Array.isArray(matchedCustomer.assignedPlots)
        ? matchedCustomer.assignedPlots
        : [];
      const alreadyHas =
        plotLabel &&
        existingPlots.some(p => String(p).toUpperCase() === String(plotLabel).toUpperCase());
      const nextPlots =
        plotLabel && !alreadyHas
          ? [...existingPlots, plotLabel]
          : existingPlots;
      const nextPlotProjects = {
        ...(matchedCustomer.plotProjects || {}),
        ...(plotLabel ? { [plotLabel]: newPayment.projectId } : {}),
      };
      const addedInvestment =
        newPayment.status === 'Completed' ? amount : 0;

      const updatedCustomers = customers.map(c =>
        c.id === matchedCustomer.id
          ? {
              ...c,
              assignedPlots: nextPlots,
              plotProjects: nextPlotProjects,
              totalInvested: Number(c.totalInvested || 0) + addedInvestment,
              paymentStatus:
                newPayment.status === 'Completed' && amount > 0 && c.paymentStatus === 'Awaiting Payment'
                  ? 'Token Advance Paid'
                  : c.paymentStatus,
            }
          : c
      );
      saveCustomers(updatedCustomers);
      const syncedCust = updatedCustomers.find(c => c.id === matchedCustomer.id);
      if (syncedCust) pushCustomerToBackend(syncedCust);
    }

    return newPayment;
  },

  /** ADD a new customer on the fly (and optionally record an initial payment) */
  addCustomer(customerData) {
    const customers = loadCustomers();
    const initialPaymentAmount = Number(
      customerData.initialPayment ?? customerData.bookingAmount ?? 0
    );
    const plotNo = customerData.plotNo?.trim() || customerData.plotId?.trim() || '';
    const assignedPlots = Array.isArray(customerData.assignedPlots)
      ? customerData.assignedPlots
      : plotNo
        ? [plotNo]
        : [];
    const today = new Date().toISOString().split('T')[0];

    const newCustomer = {
      id: `cust_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      name: customerData.name.trim(),
      phone: customerData.phone?.trim() || '',
      email: customerData.email?.trim() || '',
      city: customerData.city?.trim() || 'Pune',
      address: customerData.address?.trim() || customerData.city?.trim() || 'Pune, Maharashtra',
      pan: customerData.pan?.trim()?.toUpperCase() || 'PENDING',
      aadhar: customerData.aadhar?.trim() || 'PENDING',
      projectId: customerData.projectId || 'proj_001',
      assignedPlots,
      plotProjects: plotNo ? { [plotNo]: customerData.projectId || 'proj_001' } : {},
      totalInvested: Number(customerData.totalInvested || 0),
      status: customerData.status || 'Active',
      agreementStatus: customerData.agreementStatus || 'Token Recd & Verified',
      paymentStatus:
        customerData.paymentStatus ||
        (initialPaymentAmount > 0
          ? customerData.initialPaymentStatus === 'Pending'
            ? 'Payment Pending'
            : 'Token Advance Paid'
          : 'Awaiting Payment'),
      bookingDate: customerData.bookingDate || today,
      createdAt: new Date().toISOString()
    };

    const updated = [newCustomer, ...customers];
    saveCustomers(updated);

    if (initialPaymentAmount > 0) {
      this.addPayment({
        customerId: newCustomer.id,
        customerName: newCustomer.name,
        projectId: newCustomer.projectId,
        plotId: plotNo || 'P-01',
        plotNo: plotNo || 'P-01',
        amount: initialPaymentAmount,
        type: customerData.paymentType || 'Token Advance (10%)',
        method: customerData.paymentMethod || 'RTGS / NEFT',
        status: customerData.initialPaymentStatus || 'Completed',
        bankName: customerData.bankName || 'HDFC Bank',
        transactionRef: customerData.transactionRef || '',
        notes: customerData.notes || `Initial booking payment for ${newCustomer.name}`,
      });
    }

    // If a specific plotNo and projectId were provided, sync customer assignment into layout plots
    if (plotNo && newCustomer.projectId) {
      const plots = loadPlots();
      const matchIdx = plots.findIndex(
        p =>
          p.projectId === newCustomer.projectId &&
          ((p.plotNo || '').toUpperCase() === plotNo.toUpperCase() ||
            (p.plotNumber || '').toUpperCase() === plotNo.toUpperCase())
      );
      const nextPlotStatus =
        initialPaymentAmount > 0 && customerData.initialPaymentStatus !== 'Pending'
          ? 'Sold'
          : 'Reserved';
      const plotPatch = {
        plotNo,
        plotNumber: plotNo,
        projectId: newCustomer.projectId,
        status: nextPlotStatus,
        customerId: newCustomer.id,
        customerName: newCustomer.name,
        customerPhone: newCustomer.phone,
        customerEmail: newCustomer.email,
        customerAddress: newCustomer.address,
        customerCity: newCustomer.city,
        agreementStatus: newCustomer.agreementStatus,
        paymentStatus: newCustomer.paymentStatus,
        bookingDate: newCustomer.bookingDate,
      };
      if (matchIdx !== -1) {
        plots[matchIdx] = { ...plots[matchIdx], ...plotPatch };
      } else {
        plots.push({ id: `plot-${plotNo}-${newCustomer.projectId}`, ...plotPatch });
      }
      savePlots(plots);
    }

    const savedCustomer = loadCustomers().find(c => c.id === newCustomer.id) || newCustomer;
    pushCustomerToBackend(savedCustomer);
    return savedCustomer;
  },

  /** ADD a new broker on the fly */
  addBroker(brokerData) {
    const brokers = loadBrokers();
    const newBroker = {
      id: `brok_${Date.now()}`,
      name: brokerData.name.trim(),
      contactPerson: brokerData.contactPerson?.trim() || brokerData.name.trim(),
      phone: brokerData.phone?.trim() || '',
      agency: brokerData.agency?.trim() || brokerData.name.trim(),
      reraId: brokerData.reraId?.trim() || '',
      commission: Number(brokerData.commission) || 2,
      projectId: brokerData.projectId || null,
      assignedProjects: Array.isArray(brokerData.assignedProjects)
        ? brokerData.assignedProjects
        : brokerData.projectId ? [brokerData.projectId] : [],
      status: 'Active',
      createdAt: new Date().toISOString()
    };
    const updated = [newBroker, ...brokers];
    saveBrokers(updated);
    pushBrokerToBackend(newBroker);
    return newBroker;
  },

  /** Reset to initial mock data */
  reset() {
    localStorage.removeItem(PLOTS_KEY);
    localStorage.removeItem(CUSTOMERS_KEY);
    localStorage.removeItem(BROKERS_KEY);
    localStorage.removeItem(PAYMENTS_KEY);
  }
};

export default plotService;

