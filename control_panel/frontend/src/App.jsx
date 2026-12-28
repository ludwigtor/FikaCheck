import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch, setPanelPassword } from './api';
import Login from './Login';
import Notices from './Notices';
import ReposPage from './ReposPage';
import ReviewsPage from './ReviewsPage';
import SettingsPage from './SettingsPage';
import Sidebar from './Sidebar';
import './App.css';

const PAGES = ['reviews', 'repositories', 'settings'];

// The page is kept in the address, so reload and the back button work
function usePage() {
  const read = () => {
    const name = window.location.hash.slice(1);
    return PAGES.includes(name) ? name : PAGES[0];
  };
  const [page, setPage] = useState(read);
  useEffect(() => {
    const onChange = () => setPage(read());
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);
  useEffect(() => { window.scrollTo(0, 0); }, [page]);
  const go = (name) => {
    window.location.hash = name;
    setPage(name);
  };
  return [page, go];
}

function useTheme() {
  const [theme, setTheme] = useState(() => (localStorage.getItem('theme') === 'light' ? 'light' : 'dark'));
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('theme', theme);
  }, [theme]);
  return [theme, setTheme];
}

function App() {
  const [page, go] = usePage();
  const [theme, setTheme] = useTheme();
  const [days, setDays] = useState(30);
  const [repoFilter, setRepoFilter] = useState('');
  const [data, setData] = useState(null); // { repos, totals, status }
  const [error, setError] = useState('');
  const [locked, setLocked] = useState(false);

  // Only the newest request counts: an answer for 30 days may arrive after
  // the one for all time that was asked for later
  const newest = useRef(0);
  const load = useCallback(async () => {
    const request = ++newest.current;
    const outdated = () => request !== newest.current;
    try {
      const [repos, totals, status] = await Promise.all([
        apiFetch(`/repos?days=${days}`),
        apiFetch(`/dashboard?days=${days}`),
        apiFetch('/reviewer/status'),
      ]);
      if (outdated()) return true;
      setData({ repos, totals, status, loadedAt: Date.now() });
      setLocked(false);
      setError('');
      return true;
    } catch (e) {
      if (outdated()) return false;
      if (e.status === 401) setLocked(true);
      else setError(`The panel could not load: ${e.message}`);
      return false;
    }
  }, [days]);

  // Every minute, so that a panel left open stays current
  useEffect(() => {
    load();
    const timer = setInterval(load, 60000);
    return () => clearInterval(timer);
  }, [load]);

  const unlock = async (password) => {
    setPanelPassword(password);
    const ok = await load();
    if (!ok) setPanelPassword('');
    return ok;
  };

  const toggleReviewer = async () => {
    try {
      await apiFetch(`/reviewer/${data.status.paused ? 'start' : 'pause'}`, { method: 'POST' });
      await load();
    } catch (e) {
      setError(e.message);
    }
  };

  if (locked) return <Login onUnlock={unlock} />;

  return (
    <div className="shell">
      <Sidebar
        page={page}
        onPage={go}
        paused={data?.status.paused}
        onToggle={toggleReviewer}
        theme={theme}
        onTheme={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
      />
      <main>
        <Notices error={error} problems={data?.status.problems} />
        {!data && !error && <p className="quiet">Loading...</p>}
        {data && page === 'reviews' && (
          <ReviewsPage
            totals={data.totals}
            repos={data.repos}
            refresh={data.loadedAt}
            days={days}
            onDays={setDays}
            repo={repoFilter}
            onRepo={setRepoFilter}
            onAddRepo={() => go('repositories')}
          />
        )}
        {data && page === 'repositories' && (
          <ReposPage
            repos={data.repos}
            days={days}
            onChanged={load}
            onError={setError}
            onShowReviews={(slug) => { setRepoFilter(slug); go('reviews'); }}
          />
        )}
        {data && page === 'settings' && <SettingsPage />}
      </main>
    </div>
  );
}

export default App;
