import { afterEach, expect, test } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { App } from './App';
afterEach(cleanup);
test('shows honest development status', () => {
  render(<App />);
  expect(screen.getByRole('heading', {name: 'Customer care, together.'})).toBeTruthy();
  expect(screen.getByText(/No official product data/)).toBeTruthy();
});
test('navigation selects placeholder module', () => {
  render(<App />);
  fireEvent.click(screen.getByRole('button', {name: 'Conversations'}));
  expect(screen.getByRole('heading', {name: 'Conversations'})).toBeTruthy();
  expect(screen.getByRole('button', {name: 'Conversations'}).getAttribute('aria-current')).toBe('page');
});
test('all seven Phase 1 navigation placeholders are available', () => {
  render(<App />);
  for (const name of ['Dashboard', 'Conversations', 'Support Tickets', 'Knowledge Base', 'Customers', 'Products', 'Settings']) {
    const button = screen.getByRole('button', {name});
    fireEvent.click(button);
    expect(button.getAttribute('aria-current')).toBe('page');
    expect(screen.getByText(/This module is a development placeholder/)).toBeTruthy();
  }
});

test('mobile menu exposes its expanded state', () => {
  render(<App />);
  const menu = screen.getByRole('button', {name: 'Menu'});
  expect(menu.getAttribute('aria-expanded')).toBe('false');
  fireEvent.click(menu);
  expect(menu.getAttribute('aria-expanded')).toBe('true');
  fireEvent.click(screen.getByRole('button', {name: 'Products'}));
  expect(menu.getAttribute('aria-expanded')).toBe('false');
});
