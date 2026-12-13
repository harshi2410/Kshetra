/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import React from 'react';
import Customers from '../Customers';
import Payments from './index';
import ProjectPayments from '../Projects/ProjectWorkspace/tabs/ProjectPayments';
import ProjectCustomers from '../Projects/ProjectWorkspace/tabs/ProjectCustomers';
import plotService from '../../services/plotService';

beforeEach(() => {
  localStorage.clear();
  plotService.reset();
  vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline'));
});

afterEach(() => {
  vi.restoreAllMocks();
  cleanup();
});

describe('Customer -> Payment Synchronization', () => {
  it('shows a newly added customer (without initial payment) in Payments awaiting bar and Record Payment dropdown', () => {
    const { unmount } = render(<Customers />);

    fireEvent.click(screen.getByRole('button', { name: /Add Customer/i }));
    fireEvent.change(screen.getByPlaceholderText(/e.g. Rohan Deshpande/i), {
      target: { value: 'Neha Kulkarni' },
    });
    fireEvent.change(screen.getByPlaceholderText(/\+91 98765 43210/i), {
      target: { value: '+91 99887 76655' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Save Customer/i }));

    expect(screen.getByText('Neha Kulkarni')).toBeTruthy();
    unmount();

    render(<Payments />);
    expect(screen.getByRole('button', { name: /\+ Record for Neha Kulkarni/i })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Record New Payment/i }));
    const option = screen.getByRole('option', { name: /Neha Kulkarni/i });
    expect(option).toBeTruthy();
  });

  it('automatically records an initial payment in Payments when a customer is added with a booking amount', () => {
    plotService.addCustomer({
      name: 'Siddharth Joshi',
      phone: '+91 90000 11111',
      projectId: 'proj_001',
      plotNo: 'P-22',
      initialPayment: 550000,
    });

    render(<Payments />);
    expect(screen.getByText('Siddharth Joshi')).toBeTruthy();
    expect(screen.getByText('Plot P-22')).toBeTruthy();
  });

  it('shows newly added customers in ProjectPayments Customer dropdown', () => {
    plotService.addCustomer({
      name: 'Aarav Patil',
      phone: '+91 91111 22222',
      projectId: 'proj_001',
      plotNo: 'P-18',
    });

    render(<ProjectPayments project={{ id: 'proj_001', name: 'Pune Green Enclave' }} />);
    fireEvent.click(screen.getByRole('button', { name: /Record Payment/i }));
    expect(screen.getByRole('option', { name: /Aarav Patil/i })).toBeTruthy();
  });

  it('automatically records a payment when a plot is sold with a customer and seller/broker', async () => {
    await plotService.updatePlot(
      'plot-test-99',
      {
        plotNo: 'P-99',
        plotNumber: 'P-99',
        status: 'Sold',
        price: 3450000,
        customerName: 'Kiran Deshmukh',
        customerPhone: '+91 98111 22334',
        brokerId: 'brok_001',
        brokerName: 'Suresh Realtors',
      },
      'proj_001'
    );

    const { unmount: unmountPayments } = render(<Payments />);
    expect(screen.getByText('Kiran Deshmukh')).toBeTruthy();
    expect(screen.getByText('Plot P-99')).toBeTruthy();
    expect(screen.getByText(/Seller: Suresh Realtors/i)).toBeTruthy();
    unmountPayments();

    // Updating the same sold plot should update in-place without duplicating rows
    await plotService.updatePlot(
      'plot-test-99',
      {
        plotNo: 'P-99',
        plotNumber: 'P-99',
        status: 'Sold',
        price: 3600000,
        customerName: 'Kiran Deshmukh',
        brokerId: 'brok_001',
        brokerName: 'Suresh Realtors',
      },
      'proj_001'
    );
    const matching = plotService.getAllPayments().filter(p => p.plotNo === 'P-99');
    expect(matching).toHaveLength(1);
    expect(matching[0].amount).toBe(3600000);

    // Verify Customer record is linked to plot P-99 and links back to the layout
    const cust = plotService.getAllCustomers().find(c => c.name === 'Kiran Deshmukh');
    expect(cust).toBeTruthy();
    expect(cust.assignedPlots).toContain('P-99');
    expect(cust.totalInvested).toBe(3600000);

    render(<Customers />);
    const layoutLink = screen.getByRole('link', { name: /P-99/i });
    expect(layoutLink.getAttribute('href')).toContain('/projects/proj_001/layout?plot=P-99');
  });

  it('syncs a newly added customer with plotNo into ProjectCustomers and layout plots', async () => {
    plotService.addCustomer({
      name: 'Meera Gokhale',
      phone: '+91 98222 33445',
      projectId: 'proj_001',
      plotNo: 'P-55',
      initialPayment: 2200000,
    });

    const projectPlots = await plotService.getPlotsByProject('proj_001');
    const matchedPlot = projectPlots.find(p => (p.plotNo || p.plotNumber) === 'P-55');
    expect(matchedPlot).toBeTruthy();
    expect(matchedPlot.customerName).toBe('Meera Gokhale');
    expect(matchedPlot.status).toBe('Sold');

    render(<ProjectCustomers project={{ id: 'proj_001', name: 'Pune Green Enclave' }} />);
    expect(screen.getByText('Meera Gokhale')).toBeTruthy();
    const viewPlotLink = screen.getByRole('link', { name: /P-55/i });
    expect(viewPlotLink.getAttribute('href')).toContain('/projects/proj_001/layout?plot=P-55');
  });

  it('shows all plots and separate payment records when the same customer buys 2 different plots', async () => {
    const buyer = plotService.addCustomer({
      name: 'Vikramaditya Kulkarni',
      phone: '+91 98333 44556',
      projectId: 'proj_001',
    });

    await plotService.updatePlot(
      'plot-101',
      {
        plotNo: 'P-01',
        plotNumber: 'P-01',
        status: 'Sold',
        price: 2000000,
        customerId: buyer.id,
        customerName: buyer.name,
        brokerId: 'brok_001',
        brokerName: 'Suresh Realtors',
      },
      'proj_001'
    );

    await plotService.updatePlot(
      'plot-102',
      {
        plotNo: 'P-02',
        plotNumber: 'P-02',
        status: 'Sold',
        price: 3000000,
        customerId: buyer.id,
        customerName: buyer.name,
        brokerId: 'brok_002',
        brokerName: 'Prime Properties',
      },
      'proj_001'
    );

    // Customer record has BOTH plots and cumulative totalInvested (50,00,000)
    const updatedCustomer = plotService.getAllCustomers().find(c => c.id === buyer.id);
    expect(updatedCustomer.assignedPlots).toEqual(['P-01', 'P-02']);
    expect(updatedCustomer.totalInvested).toBe(5000000);

    // Payments has 2 separate payment records (one for P-01, one for P-02)
    const custPayments = plotService.getAllPayments().filter(p => p.customerId === buyer.id);
    expect(custPayments).toHaveLength(2);
    expect(custPayments.map(p => p.plotNo).sort()).toEqual(['P-01', 'P-02']);

    const { unmount } = render(<Customers />);
    const custRow = screen.getByText('Vikramaditya Kulkarni').closest('tr');
    expect(custRow.textContent).toContain('P-01');
    expect(custRow.textContent).toContain('P-02');
    const rowLinks = Array.from(custRow.querySelectorAll('a'));
    expect(rowLinks.map(a => a.getAttribute('href'))).toEqual([
      '/projects/proj_001/layout?plot=P-01',
      '/projects/proj_001/layout?plot=P-02',
    ]);
    unmount();

    const { unmount: unmountProjCust } = render(
      <ProjectCustomers project={{ id: 'proj_001', name: 'Pune Green Enclave' }} />
    );
    const projRow = screen.getByText('Vikramaditya Kulkarni').closest('tr');
    const projLinks = Array.from(projRow.querySelectorAll('a')).map(a => a.getAttribute('href'));
    expect(projLinks).toContain('/projects/proj_001/layout?plot=P-01');
    expect(projLinks).toContain('/projects/proj_001/layout?plot=P-02');
    unmountProjCust();

    render(<Payments />);
    expect(screen.getAllByText('Vikramaditya Kulkarni').length).toBeGreaterThanOrEqual(2);
  });

  it('isolates inside-project Customers & Payments strictly to that project while outside views cover and filter all projects', async () => {
    // Seed a buyer exclusively in proj_custom
    plotService.addCustomer({
      name: 'Rohan Joshi',
      phone: '+91 97777 88888',
      projectId: 'proj_custom',
      plotNo: 'P-88',
      initialPayment: 1400000,
    });

    // Empty project starts with 0 payments & 0 customers (no fake demo leakage)
    const { unmount: unmountEmpty } = render(
      <ProjectPayments project={{ id: 'proj_empty', name: 'Empty Meadow' }} />
    );
    expect(screen.getByText(/No payments recorded for Empty Meadow yet/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Record Payment/i }));
    expect(screen.queryByRole('option', { name: /Aarav Deshmukh/i })).toBeNull();
    expect(screen.queryByRole('option', { name: /Rohan Joshi/i })).toBeNull();
    unmountEmpty();

    // proj_custom Payments ONLY shows Rohan Joshi & links directly to proj_custom map
    const { unmount: unmountCustomPay } = render(
      <ProjectPayments project={{ id: 'proj_custom', name: 'Custom Heights' }} />
    );
    expect(screen.getByText('Rohan Joshi')).toBeTruthy();
    expect(screen.queryByText('Aarav Deshmukh')).toBeNull();
    const mapBadgeLink = screen.getByRole('link', { name: /Plot P-88/i });
    expect(mapBadgeLink.getAttribute('href')).toBe('/projects/proj_custom/layout?plot=P-88');
    fireEvent.click(screen.getByRole('button', { name: /Record Payment/i }));
    expect(screen.getByRole('option', { name: /Rohan Joshi/i })).toBeTruthy();
    expect(screen.queryByRole('option', { name: /Aarav Deshmukh/i })).toBeNull();
    unmountCustomPay();

    // proj_custom Customers ONLY shows Rohan Joshi & links directly to proj_custom map
    const { unmount: unmountCustomCust } = render(
      <ProjectCustomers project={{ id: 'proj_custom', name: 'Custom Heights' }} />
    );
    expect(screen.getByText('Rohan Joshi')).toBeTruthy();
    expect(screen.queryByText('Aarav Deshmukh')).toBeNull();
    const custMapLink = screen.getByRole('link', { name: /P-88/i });
    expect(custMapLink.getAttribute('href')).toBe('/projects/proj_custom/layout?plot=P-88');
    unmountCustomCust();

    // Outside Payments shows ALL projects & lets user filter by project
    render(<Payments />);
    expect(screen.getByText('Rohan Joshi')).toBeTruthy();
    expect(screen.getAllByText('Aarav Deshmukh').length).toBeGreaterThanOrEqual(1);
    const outsidePlotLink = screen.getByRole('link', { name: /Plot P-88/i });
    expect(outsidePlotLink.getAttribute('href')).toBe('/projects/proj_custom/layout?plot=P-88');

    fireEvent.change(screen.getByLabelText(/Filter payments by project/i), {
      target: { value: 'a1b2c3d4-2222-4000-8000-000000000002' },
    });
    expect(screen.queryByText('Rohan Joshi')).toBeNull();
  });

  it('reconciles customer records, plots, and totals across outside portfolio, inside project, payments, and plot reversals', async () => {
    const buyer = plotService.addCustomer({
      name: 'Siddharth Deshpande',
      phone: '+91 96666 55555',
      projectId: 'proj_001',
    });

    await plotService.updatePlot(
      'plot-m1',
      { plotNo: 'P-11', plotNumber: 'P-11', status: 'Sold', price: 2000000, customerId: buyer.id, customerName: buyer.name },
      'proj_001'
    );
    await plotService.updatePlot(
      'plot-m2',
      { plotNo: 'P-22', plotNumber: 'P-22', status: 'Sold', price: 3000000, customerId: buyer.id, customerName: buyer.name },
      'proj_custom'
    );

    // Outside Customers (All Projects) matches cumulative 50L and both plots
    const { unmount: unmountOutAll } = render(<Customers />);
    const outRow = screen.getByText('Siddharth Deshpande').closest('tr');
    expect(outRow.textContent).toContain('P-11');
    expect(outRow.textContent).toContain('P-22');
    expect(outRow.textContent).toContain('₹50.00 L');
    unmountOutAll();

    // Inside proj_custom ProjectCustomers shows only P-22 & ₹30.00 L
    const { unmount: unmountInCustom } = render(
      <ProjectCustomers project={{ id: 'proj_custom', name: 'Custom Heights' }} />
    );
    const inRow = screen.getByText('Siddharth Deshpande').closest('tr');
    expect(inRow.textContent).toContain('P-22');
    expect(inRow.textContent).not.toContain('P-11');
    expect(inRow.textContent).toContain('₹30.00 L');
    unmountInCustom();

    // Flipping P-22 back to Available reverses auto-sale payment and updates customer records
    await plotService.updatePlot(
      'plot-m2',
      { plotNo: 'P-22', plotNumber: 'P-22', status: 'Available' },
      'proj_custom'
    );

    const { unmount: unmountOutAfter } = render(<Customers />);
    const afterRow = screen.getByText('Siddharth Deshpande').closest('tr');
    expect(afterRow.textContent).toContain('P-11');
    expect(afterRow.textContent).not.toContain('P-22');
    expect(afterRow.textContent).toContain('₹20.00 L');
    unmountOutAfter();

    render(<ProjectPayments project={{ id: 'proj_custom', name: 'Custom Heights' }} />);
    expect(screen.getByText(/No payments recorded for Custom Heights yet/i)).toBeTruthy();
  });

  it('hydrates customers and payments dynamically from backend CRM endpoint for cross-device mobile sync', async () => {
    const origFetch = globalThis.fetch;
    globalThis.fetch = vi.fn().mockImplementation((url) => {
      if (String(url).includes('/crm/state')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            customers: [
              {
                id: 'cust_remote_1',
                name: 'Devika Nene',
                phone: '+91 97700 11223',
                projectId: 'proj_mobile',
                assignedPlots: ['P-44'],
                plotProjects: { 'P-44': 'proj_mobile' },
                totalInvested: 1600000,
                status: 'Active',
              },
            ],
            payments: [
              {
                id: 'pay_remote_1',
                customerId: 'cust_remote_1',
                customerName: 'Devika Nene',
                projectId: 'proj_mobile',
                plotId: 'P-44',
                plotNo: 'P-44',
                amount: 1600000,
                type: 'Full Payment (100%)',
                method: 'UPI / Net Banking',
                status: 'Completed',
                receipt: 'REC-REMOTE-44',
              },
            ],
            brokers: [],
          }),
        });
      }
      return Promise.reject(new Error('offline'));
    });

    try {
      await plotService.syncFromBackend(true);
      const { unmount } = render(
        <ProjectCustomers project={{ id: 'proj_mobile', name: 'Mobile Estate' }} />
      );
      expect(screen.getByText('Devika Nene')).toBeTruthy();
      expect(screen.getByText('P-44')).toBeTruthy();
      expect(screen.getByText('₹16.00 L')).toBeTruthy();
      unmount();

      render(<ProjectPayments project={{ id: 'proj_mobile', name: 'Mobile Estate' }} />);
      expect(screen.getByText('Devika Nene')).toBeTruthy();
      expect(screen.getByText('REC-REMOTE-44')).toBeTruthy();
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});
