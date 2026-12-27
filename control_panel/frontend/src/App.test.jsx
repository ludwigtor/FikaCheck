import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { sortRows } from './Activity';
import App from './App';

let answers;
let calls;

const repo = (n, extra) => ({
  name: `Repo ${n}`, slug: `me/repo-${n}`, provider: 'github', enabled: true, my_own_setting: 5,
  stats: { prs_reviewed: n, issues_found: n * 2, hours_saved_estimate: n / 2 }, ...extra,
});

beforeEach(() => {
  localStorage.clear();
  calls = [];
  answers = {
    '/api/repos': [1, 2, 3, 4, 5, 6, 7].map((n) => repo(n)),
    '/api/dashboard': {
      prs_reviewed: 28, issues_found: 56, hours_saved_estimate: 14,
      by_severity: { critical: 4, warning: 9 }, by_category: { bug: 3, security: 10 },
    },
    '/api/reviewer/status': {
      paused: false, problems: [],
      budget: { monthly_usd: null, daily_usd: null, spent_month_usd: 1.5, spent_today_usd: 0 },
    },
    '/api/reviews': [{
      repo: 'me/repo-7', pr_id: 12, title: 'Add oat milk', ok: true, comments: 2, commit: 'abc1234',
      findings: { 'severity:critical': 2 }, url: 'https://github.com/me/repo-7/pull/12', timestamp: '2026-12-01T10:00:00',
    }],
    '/api/ai': {
      provider: 'openai', model: 'gpt-6.2-sol', effort: 'medium',
      providers: [
        { provider: 'openai', default_model: 'gpt-6.2-sol', has_key: true, key_variable: 'OPENAI_API_KEY',
          models: [{ model: 'gpt-6.2-sol', input_usd: 2, output_usd: 10 }] },
        { provider: 'anthropic', default_model: 'claude-opus-5-6', has_key: false, key_variable: 'ANTHROPIC_API_KEY',
          models: [{ model: 'claude-opus-5-6', input_usd: 4, output_usd: 20 }] },
      ],
    },
  };
  vi.stubGlobal('fetch', vi.fn(async (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', headers: options.headers, body: options.body && JSON.parse(options.body) });
    const answer = answers[url.split('?')[0]] ?? {};
    const status = answer.status_code || 200;
    return { ok: status < 400, status, json: async () => answer };
  }));
});

afterEach(cleanup);

test('shows totals, breakdown and the five most active repositories', async () => {
  render(<App />);
  expect(await screen.findByText('28')).toBeTruthy();
  expect(screen.getByText('🔴 Critical')).toBeTruthy();
  const table = screen.getByRole('table');
  expect(within(table).getAllByRole('row')).toHaveLength(6);
  fireEvent.click(screen.getByText('Show all 7'));
  expect(within(table).getAllByRole('row')).toHaveLength(8);
});

test('switches between 30 days and all time', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'All time' }));
  await waitFor(() => expect(calls.some((c) => c.url === '/api/dashboard?days=0')).toBe(true));
  expect(await screen.findByRole('heading', { name: 'All time' })).toBeTruthy();
});

test('problems are shown, and the budget only when there is one', async () => {
  answers['/api/reviewer/status'].problems = [{ key: 'ai', message: 'The model was shut down' }];
  const { unmount } = render(<App />);
  expect((await screen.findByRole('alert')).textContent).toContain('The model was shut down');
  expect(screen.queryByLabelText('Budget')).toBeNull();
  unmount();
  answers['/api/reviewer/status'].budget.monthly_usd = 20;
  render(<App />);
  expect((await screen.findByLabelText('Budget')).textContent).toContain('$1.50 of $20.00');
});

test('a repository name leads to its pull requests', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'Repo 7' }));
  const link = await screen.findByRole('link', { name: '#12 Add oat milk' });
  expect(link.href).toBe('https://github.com/me/repo-7/pull/12');
  expect(calls.at(-1).url).toBe('/api/reviews?days=30&repo=me%2Frepo-7');
  fireEvent.keyDown(window, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).toBeNull();
});

test('a vendor without a key cannot be saved', async () => {
  render(<App />);
  fireEvent.click(await screen.findByText('🤖 AI model'));
  fireEvent.change(await screen.findByLabelText('Vendor'), { target: { value: 'anthropic' } });
  expect(screen.getByLabelText('Model').value).toBe('claude-opus-5-6');
  expect(screen.getByText(/ANTHROPIC_API_KEY/)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Save' }).disabled).toBe(true);
});

test('pausing a repository sends only what it knows about', async () => {
  answers['/api/repos'] = [repo(1)];
  render(<App />);
  fireEvent.click(await screen.findByTitle('Disable'));
  await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
  const put = calls.find((c) => c.method === 'PUT');
  expect(put.url).toBe('/api/repos/me%2Frepo-1');
  expect(put.body).toEqual({ name: 'Repo 1', slug: 'me/repo-1', provider: 'github', enabled: false });
});

test('validation errors are readable', async () => {
  const alert = vi.fn();
  vi.stubGlobal('alert', alert);
  vi.spyOn(console, 'error').mockImplementation(() => {});
  render(<App />);
  fireEvent.click(await screen.findByText('+ Add Repository'));
  fireEvent.change(screen.getByLabelText('Repository Name'), { target: { value: 'x' } });
  fireEvent.change(screen.getByLabelText('Repository Slug *'), { target: { value: 'https://github.com/me/x' } });
  answers['/api/repos'] = { status_code: 422, detail: [{ loc: ['body', 'slug'], msg: 'Value error, Not a link' }] };
  fireEvent.click(screen.getByRole('button', { name: 'Add Repository' }));
  await waitFor(() => expect(alert).toHaveBeenCalled());
  expect(alert.mock.calls[0][0]).toContain('slug: Not a link');
});

test('asks for the password and sends it', async () => {
  const open = answers['/api/repos'];
  answers['/api/repos'] = { status_code: 401 };
  render(<App />);
  const field = await screen.findByPlaceholderText('Panel password');
  answers['/api/repos'] = open;
  fireEvent.change(field, { target: { value: 'fika' } });
  fireEvent.click(screen.getByText('Unlock'));
  expect(await screen.findByText('28')).toBeTruthy();
  expect(calls.at(-1).headers.Authorization).toBe('Bearer fika');
});

test('sorting ignores case and does not change the original', () => {
  const rows = [{ name: 'b' }, { name: 'A' }, { name: 'c' }];
  expect(sortRows(rows, 'name', 'asc').map((r) => r.name)).toEqual(['A', 'b', 'c']);
  expect(rows[0].name).toBe('b');
});
