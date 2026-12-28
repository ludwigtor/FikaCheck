import React, { useState } from 'react';
import { apiFetch } from './api';
import RepoDrawer from './RepoDrawer';

const HOSTS = { github: 'GitHub', gitlab: 'GitLab', bitbucket: 'Bitbucket' };
const address = (slug) => `/repos/${encodeURIComponent(slug)}`;

export function sortRepos(repos, by) {
  const name = (r) => r.name || r.slug;
  const byName = (a, b) => name(a).localeCompare(name(b), undefined, { sensitivity: 'base' });
  return [...repos].sort((a, b) =>
    by === 'name' ? byName(a, b) : (b.stats?.prs_reviewed || 0) - (a.stats?.prs_reviewed || 0) || byName(a, b)
  );
}

function ReposPage({ repos, days, onChanged, onError, onShowReviews }) {
  const [editing, setEditing] = useState(null); // a repository, {} for a new one
  const [by, setBy] = useState('activity');

  const toggle = async ({ name, slug, provider, enabled }) => {
    try {
      await apiFetch(address(slug), {
        method: 'PUT',
        json: { name: name || slug, slug, provider: provider || 'github', enabled: !enabled },
      });
      await onChanged();
    } catch (e) {
      onError(e.message);
    }
  };

  const save = async (values) => {
    if (editing.slug) await apiFetch(address(editing.slug), { method: 'PUT', json: values });
    else await apiFetch('/repos', { method: 'POST', json: values });
    setEditing(null);
    await onChanged();
  };

  const remove = async () => {
    await apiFetch(address(editing.slug), { method: 'DELETE' });
    setEditing(null);
    await onChanged();
  };

  return (
    <>
      <header className="page-head">
        <h1>Repositories</h1>
        <button className="button primary" onClick={() => setEditing({})}>Add repository</button>
      </header>

      {repos.length === 0
        ? <p className="quiet">None yet. Add the first one, then press Start reviewing.</p>
        : (
          <>
            <div className="filters">
              <select aria-label="Sort by" value={by} onChange={(e) => setBy(e.target.value)}>
                <option value="activity">Most reviewed first</option>
                <option value="name">By name</option>
              </select>
              <span className="quiet">{days ? `Numbers for the last ${days} days` : 'Numbers for all time'}</span>
            </div>
            <ul className="repos">
              {sortRepos(repos, by).map((r) => (
                <li key={r.slug} className={r.enabled ? '' : 'off'}>
                  <button
                    className="switch"
                    role="switch"
                    aria-checked={!!r.enabled}
                    aria-label={`Review ${r.name || r.slug}`}
                    onClick={() => toggle(r)}
                  />
                  <div className="repo-name">
                    <strong>{r.name || r.slug}</strong>
                    <p className="quiet">
                      {r.slug}, {HOSTS[r.provider] || 'GitHub'}
                      {r.ticket_project && `, tickets from ${r.ticket_project}`}
                    </p>
                  </div>
                  <button className="text-button" onClick={() => onShowReviews(r.slug)}>
                    {r.stats?.prs_reviewed || 0} reviewed, {r.stats?.issues_found || 0} found
                  </button>
                  <button className="button" aria-label={`Edit ${r.name || r.slug}`} onClick={() => setEditing(r)}>
                    Edit
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}

      {editing && (
        <RepoDrawer repo={editing} onClose={() => setEditing(null)} onSave={save} onRemove={remove} />
      )}
    </>
  );
}

export default ReposPage;
