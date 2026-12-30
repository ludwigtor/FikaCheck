import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import App from './App';
import { sortRepos } from './ReposPage';
import { groupByDay } from './ReviewsPage';

let answers;
let calls;

const repo = (n, extra) => ({
  name: `Repo ${n}`, slug: `me/repo-${n}`, provider: 'github', enabled: true, my_own_setting: 5,
  stats: { prs_reviewed: n, issues_found: n * 2 }, ...extra,
});
const review = (extra) => ({
  repo: 'me/repo-2', pr_id: 12, title: 'Add oat milk', ok: true, comments: 2, model: 'gpt-6.2-sol',
  findings: { 'severity:critical': 2 }, url: 'https://github.com/me/repo-2/pull/12',
  timestamp: '2026-12-01T10:00:00', ...extra,
});

beforeEach(() => {
  localStorage.clear();
  window.location.hash = '';
  // Newer browsers return a promise here, which React must not get hold of
  vi.stubGlobal('scrollTo', () => Promise.resolve());
  calls = [];
  answers = {
    '/api/repos': [repo(1), repo(2)],
    '/api/dashboard': {
      prs_reviewed: 28, issues_found: 1, hours_saved_estimate: 14,
      by_severity: { critical: 4 }, by_category: { bug: 3, 'code-quality': 10 },
    },
    '/api/reviewer/status': { paused: false, problems: [] },
    '/api/reviews': [
      review(),
      review({ title: 'Tidy up', comments: 0, findings: {}, timestamp: '2026-12-01T09:00:00' }),
      review({ title: 'Broken one', ok: false, comments: 0, findings: {}, url: null, timestamp: '2026-11-30T09:00:00' }),
    ],
    '/api/ai': {
      provider: 'openai', model: 'gpt-6.2-sol', effort: 'medium',
      providers: [
        { provider: 'openai', default_model: 'gpt-6.2-sol', has_key: true, key_variable: 'OPENAI_API_KEY',
          models: ['gpt-6.2-sol', 'gpt-6-luna'] },
        { provider: 'anthropic', default_model: 'claude-opus-5-6', has_key: false, key_variable: 'ANTHROPIC_API_KEY',
          models: ['claude-opus-5-6'] },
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

const open = async (page) => fireEvent.click(await screen.findByRole('link', { name: page }));
const sent = (method) => calls.find((c) => c.method === method);

test('the first page tells what was found, day by day', async () => {
  render(<App />);
  expect(await screen.findByText('28 pull requests reviewed, 1 issue found.')).toBeTruthy();
  const link = await screen.findByRole('link', { name: 'Add oat milk' });
  expect(link.href).toBe('https://github.com/me/repo-2/pull/12');
  expect(screen.getByText('2 critical')).toBeTruthy();
  expect(screen.getByText('Clean')).toBeTruthy();
  expect(screen.getByText('Code quality')).toBeTruthy();
});

test('reviews can be narrowed down', async () => {
  render(<App />);
  await screen.findByText('Tidy up');
  fireEvent.click(screen.getByLabelText('Only with findings'));
  expect(screen.queryByText('Tidy up')).toBeNull();
  expect(screen.getByText('Broken one')).toBeTruthy(); // failures are never hidden
  fireEvent.click(screen.getByRole('button', { name: 'All time' }));
  await waitFor(() => expect(calls.some((c) => c.url === '/api/reviews?days=0&limit=500')).toBe(true));
});

test('a slow answer does not replace a newer one', async () => {
  render(<App />);
  await screen.findByText('28 pull requests reviewed, 1 issue found.');
  const totals = answers['/api/dashboard'];
  let finish;
  const usual = fetch.getMockImplementation();
  fetch.mockImplementation(async (url, options) => {
    if (url === '/api/dashboard?days=0') {
      await new Promise((resolve) => { finish = resolve; });
      return { ok: true, status: 200, json: async () => ({ ...totals, prs_reviewed: 999 }) };
    }
    return usual(url, options);
  });
  fireEvent.click(screen.getByRole('button', { name: 'All time' }));
  await waitFor(() => expect(finish).toBeTruthy());
  answers['/api/dashboard'] = { ...totals, prs_reviewed: 30 };
  fireEvent.click(screen.getByRole('button', { name: '30 days' }));
  await screen.findByText('30 pull requests reviewed, 1 issue found.');
  await act(async () => { finish(); });
  expect(screen.queryByText(/999/)).toBeNull();
});

test('the keyboard stays in the form and returns afterwards', async () => {
  render(<App />);
  await open('Repositories');
  const edit = await screen.findByRole('button', { name: 'Edit Repo 1' });
  edit.focus();
  fireEvent.click(edit);
  const form = screen.getByRole('dialog');
  expect(document.activeElement).toBe(form);
  const close = within(form).getByRole('button', { name: 'Close' });
  const remove = within(form).getByRole('button', { name: 'Remove' });
  fireEvent.keyDown(form, { key: 'Tab', shiftKey: true });
  expect(document.activeElement).toBe(remove);
  fireEvent.keyDown(remove, { key: 'Tab' });
  expect(document.activeElement).toBe(close);
  fireEvent.click(close);
  expect(document.activeElement).toBe(edit);
  fireEvent.click(screen.getByRole('button', { name: 'Add repository' }));
  expect(document.activeElement).toBe(screen.getByLabelText(/^Path/));
});

test('a repository leads to its reviews', async () => {
  render(<App />);
  await open('Repositories');
  fireEvent.click(await screen.findByText('2 reviewed, 4 found'));
  await waitFor(() => expect(calls.at(-1).url).toBe('/api/reviews?days=30&limit=500&repo=me%2Frepo-2'));
  expect(screen.getByLabelText('Repository').value).toBe('me/repo-2');
});

test('problems are shown on every page', async () => {
  answers['/api/reviewer/status'].problems = [{ key: 'ai', message: 'The model was shut down' }];
  render(<App />);
  expect((await screen.findByRole('alert')).textContent).toContain('The model was shut down');
  await open('Settings');
  expect(screen.getByRole('alert').textContent).toContain('The model was shut down');
});

test('starting and pausing', async () => {
  answers['/api/reviewer/status'].paused = true;
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'Start reviewing' }));
  await waitFor(() => expect(sent('POST').url).toBe('/api/reviewer/start'));
});

test('switching a repository off sends only what is known to change', async () => {
  render(<App />);
  await open('Repositories');
  fireEvent.click(await screen.findByRole('switch', { name: 'Review Repo 1' }));
  await waitFor(() => expect(sent('PUT')).toBeTruthy());
  expect(sent('PUT').url).toBe('/api/repos/me%2Frepo-1');
  expect(sent('PUT').body).toEqual({ name: 'Repo 1', slug: 'me/repo-1', provider: 'github', enabled: false });
});

test('editing does not switch a disabled repository on', async () => {
  answers['/api/repos'] = [repo(1, { enabled: false })];
  render(<App />);
  await open('Repositories');
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Repo 1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(sent('PUT')).toBeTruthy());
  expect(sent('PUT').body).not.toHaveProperty('enabled');
  expect(sent('PUT').body.custom_prompt).toBeNull();
});

test('mistakes are explained in the form, which stays open', async () => {
  render(<App />);
  await open('Repositories');
  fireEvent.click(await screen.findByRole('button', { name: 'Add repository' }));
  const form = screen.getByRole('dialog');
  fireEvent.change(within(form).getByLabelText(/^Path/), { target: { value: 'https://github.com/me/x' } });
  fireEvent.change(within(form).getByLabelText('Display name'), { target: { value: 'x' } });
  answers['/api/repos'] = { status_code: 422, detail: [{ loc: ['body', 'slug'], msg: 'Value error, Not a link' }] };
  fireEvent.click(within(form).getByRole('button', { name: 'Add' }));
  expect((await within(form).findByRole('alert')).textContent).toBe('slug: Not a link');
  fireEvent.keyDown(window, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).toBeNull();
});

test('removing asks first', async () => {
  const confirm = vi.fn(() => false);
  vi.stubGlobal('confirm', confirm);
  render(<App />);
  await open('Repositories');
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Repo 1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
  expect(confirm).toHaveBeenCalled();
  expect(sent('DELETE')).toBeUndefined();
});

test('a vendor without a key cannot be saved', async () => {
  render(<App />);
  await open('Settings');
  fireEvent.click(await screen.findByLabelText(/Claude/));
  expect(screen.getByLabelText('Model').value).toBe('claude-opus-5-6');
  expect(screen.getByText('Needs ANTHROPIC_API_KEY in .env')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Save' }).disabled).toBe(true);
  fireEvent.click(screen.getByLabelText(/OpenAI/));
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(sent('PUT').body).toEqual({ provider: 'openai', model: 'gpt-6.2-sol', effort: 'medium' }));
});

test('asks for the password and sends it', async () => {
  const list = answers['/api/repos'];
  answers['/api/repos'] = { status_code: 401 };
  render(<App />);
  const field = await screen.findByLabelText('Password');
  fireEvent.change(field, { target: { value: 'fel' } });
  fireEvent.click(screen.getByText('Open the panel'));
  expect(await screen.findByText('That password is not right.')).toBeTruthy();
  answers['/api/repos'] = list;
  fireEvent.change(field, { target: { value: 'fika' } });
  fireEvent.click(screen.getByText('Open the panel'));
  expect(await screen.findByText(/28 pull requests/)).toBeTruthy();
  expect(calls.at(-1).headers.Authorization).toBe('Bearer fika');
});

test('days are named, and repositories sorted', () => {
  const now = new Date('2026-12-27T12:00:00');
  const days = groupByDay(
    ['2026-12-27T10:00:00', '2026-12-27T08:00:00', '2026-12-26T08:00:00', '2025-12-24T08:00:00'].map((timestamp) => ({ timestamp })),
    now
  );
  expect(days.map((d) => [d.label, d.reviews.length])).toEqual([
    ['Today', 2], ['Yesterday', 1], ['Wednesday 24 December 2025', 1],
  ]);
  const repos = [repo(1, { name: 'b' }), repo(2, { name: 'C' }), repo(2, { name: 'a' })];
  expect(sortRepos(repos, 'activity').map((r) => r.name)).toEqual(['a', 'C', 'b']);
  expect(sortRepos(repos, 'name').map((r) => r.name)).toEqual(['a', 'b', 'C']);
});
