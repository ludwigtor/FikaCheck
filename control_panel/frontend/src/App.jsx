import React, { useState, useEffect, useCallback } from 'react';
import Dashboard from './Dashboard';
import RepoStats from './RepoStats';
import RepoList from './RepoList';
import AddRepoModal from './AddRepoModal';
import { apiFetch, setPanelPassword } from './api';
import './App.css';

function App() {
  const [repos, setRepos] = useState([]);
  const [dashboard, setDashboard] = useState(null);
  const [showAddModal, setShowAddModal] = useState(false);
  const [editingRepo, setEditingRepo] = useState(null);
  const [loading, setLoading] = useState(true);
  const [reviewerPaused, setReviewerPaused] = useState(true);
  const [reviewerLoading, setReviewerLoading] = useState(false);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [pwInput, setPwInput] = useState('');
  const [loginError, setLoginError] = useState('');
  const [theme, setTheme] = useState(() => {
    const saved = typeof window !== 'undefined' ? localStorage.getItem('theme') : null;
    if (saved === 'dark' || saved === 'light') return saved;
    // Default to dark mode for first-time users
    return 'dark';
  });

  // Apply theme to <html> so CSS variables flip site-wide
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('theme', theme);
  }, [theme]);

  const toggleTheme = () => setTheme((t) => (t === 'dark' ? 'light' : 'dark'));

  // Returns true on success, false when the panel password is missing/wrong
  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [reposRes, dashRes, statusRes] = await Promise.all([
        apiFetch('/repos'),
        apiFetch('/dashboard'),
        apiFetch('/reviewer/status')
      ]);
      setRepos(await reposRes.json());
      setDashboard(await dashRes.json());
      setReviewerPaused((await statusRes.json()).paused);
      setNeedsLogin(false);
      return true;
    } catch (error) {
      if (error.status === 401) {
        setNeedsLogin(true);
      } else {
        console.error('Failed to fetch data:', error);
      }
      return false;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const fetchData = loadAll;

  const handleLogin = async (e) => {
    e.preventDefault();
    setPanelPassword(pwInput.trim());
    setLoginError('');
    const ok = await loadAll();
    if (!ok) {
      setPanelPassword('');
      setLoginError('Wrong password — try again.');
    } else {
      setPwInput('');
    }
  };

  const handleAuthError = (error, action) => {
    if (error.status === 401) {
      setPanelPassword('');
      setNeedsLogin(true);
    } else {
      alert(`Failed to ${action}: ${error.message}`);
      console.error(error);
    }
  };

  const handleToggleReviewer = async () => {
    setReviewerLoading(true);
    try {
      const endpoint = reviewerPaused ? 'start' : 'pause';
      const res = await apiFetch(`/reviewer/${endpoint}`, { method: 'POST' });
      setReviewerPaused((await res.json()).paused);
    } catch (error) {
      handleAuthError(error, 'toggle reviewer');
    } finally {
      setReviewerLoading(false);
    }
  };

  const handleAddRepo = () => {
    setEditingRepo(null);
    setShowAddModal(true);
  };

  const handleEditRepo = (repo) => {
    setEditingRepo(repo);
    setShowAddModal(true);
  };

  const handleDeleteRepo = async (slug) => {
    if (!window.confirm(`Delete repository ${slug}?`)) return;

    try {
      await apiFetch(`/repos/${encodeURIComponent(slug)}`, { method: 'DELETE' });
      await fetchData();
    } catch (error) {
      handleAuthError(error, 'delete repository');
    }
  };

  const handleToggleEnabled = async (repo) => {
    try {
      const updated = { ...repo, enabled: !repo.enabled };
      await apiFetch(`/repos/${encodeURIComponent(repo.slug)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(updated)
      });
      await fetchData();
    } catch (error) {
      handleAuthError(error, 'update repository');
    }
  };

  const handleSaveRepo = async (repoData) => {
    try {
      const method = editingRepo ? 'PUT' : 'POST';
      const url = editingRepo
        ? `/repos/${encodeURIComponent(editingRepo.slug)}`
        : '/repos';

      await apiFetch(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(repoData)
      });

      setShowAddModal(false);
      await fetchData();
    } catch (error) {
      handleAuthError(error, 'save repository');
    }
  };

  if (needsLogin) {
    return (
      <div className="app">
        <div className="login-wrap">
          <form className="login-card" onSubmit={handleLogin}>
            <img src="/logo.png" alt="" className="login-logo" />
            <h1>FikaCheck</h1>
            <p className="login-hint">This control panel is password protected.</p>
            <input
              type="password"
              placeholder="Panel password"
              value={pwInput}
              onChange={(e) => setPwInput(e.target.value)}
              autoFocus
            />
            {loginError && <div className="login-error">{loginError}</div>}
            <button className="btn btn-primary" type="submit">Unlock</button>
          </form>
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="app">
        <div className="loading">Loading...</div>
      </div>
    );
  }

  return (
    <div className="app">
      {/* Top bar: brand on the left, reviewer control + theme on the right */}
      <header className="topbar">
        <div className="topbar-brand">
          <img src="/logo.png" alt="" className="topbar-logo" />
          <div className="topbar-titles">
            <h1>FikaCheck</h1>
            <span className="topbar-tagline">Your code gets reviewed while you have fika</span>
          </div>
        </div>
        <div className="topbar-controls">
          <div className="reviewer-status">
            <span className={`status-dot ${reviewerPaused ? 'paused' : 'running'}`} />
            <span className="status-label">
              {reviewerPaused ? 'Paused' : 'Running'}
            </span>
          </div>
          <button
            className={`reviewer-btn ${reviewerPaused ? 'btn-start' : 'btn-pause'}`}
            onClick={handleToggleReviewer}
            disabled={reviewerLoading}
          >
            {reviewerLoading
              ? '...'
              : reviewerPaused
              ? '▶ Start'
              : '⏸ Pause'}
          </button>
          <button
            className="theme-toggle"
            onClick={toggleTheme}
            title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
            aria-label="Toggle theme"
          >
            {theme === 'dark' ? '☀️' : '🌙'}
          </button>
        </div>
      </header>

      <main className="main">
        <Dashboard stats={dashboard} />

        <RepoList
          repos={repos}
          onAdd={handleAddRepo}
          onEdit={handleEditRepo}
          onDelete={handleDeleteRepo}
          onToggleEnabled={handleToggleEnabled}
        />

        <RepoStats repos={repos} />
      </main>

      {showAddModal && (
        <AddRepoModal
          repo={editingRepo}
          onClose={() => setShowAddModal(false)}
          onSave={handleSaveRepo}
        />
      )}
    </div>
  );
}

export default App;
