import React from 'react';

const PROVIDER_ICONS = {
  github: '🐙',
  gitlab: '🦊',
  bitbucket: '🪣',
};

function RepoCard({ repo, onEdit, onDelete, onToggleEnabled }) {
  const providerIcon = PROVIDER_ICONS[repo.provider] || '📦';
  return (
    <div className={`repo-card ${!repo.enabled ? 'disabled' : ''}`}>
      <div className="repo-header">
        <div className="repo-title">
          <h3>{repo.enabled ? '✅' : '⏸️'} {repo.slug}</h3>
          <span className="repo-tech">{repo.name}</span>
        </div>
        <div className="repo-actions">
          <button className="btn btn-sm" onClick={() => onToggleEnabled(repo)} title={repo.enabled ? 'Disable' : 'Enable'}>
            {repo.enabled ? '⏸️' : '▶️'}
          </button>
          <button className="btn btn-sm" onClick={() => onEdit(repo)}>Edit</button>
          <button className="btn btn-sm btn-danger" onClick={() => onDelete(repo.slug)}>Delete</button>
        </div>
      </div>
      <div className="repo-info">
        <div className="repo-meta">
          <span className="badge">{providerIcon} {repo.provider || 'github'}</span>
          {repo.ticket_project && <span className="badge">🎫 {repo.ticket_project}</span>}
          {!repo.enabled && <span className="badge badge-disabled">Disabled</span>}
        </div>
        <div className="repo-numbers">
          <span>{repo.stats?.prs_reviewed || 0} PRs reviewed</span>
          <span>•</span>
          <span>{repo.stats?.issues_found || 0} issues found</span>
        </div>
      </div>
    </div>
  );
}

function RepoList({ repos, onAdd, onEdit, onDelete, onToggleEnabled }) {
  return (
    <div className="repo-section">
      <div className="section-header">
        <h2>Repositories</h2>
        <button className="btn btn-primary" onClick={onAdd}>
          + Add Repository
        </button>
      </div>

      {repos.length === 0 ? (
        <div className="empty-state">No repositories configured. Click "Add Repository" to get started.</div>
      ) : (
        <div className="repo-grid">
          {repos.map(repo => (
            <RepoCard key={repo.slug} repo={repo} onEdit={onEdit} onDelete={onDelete} onToggleEnabled={onToggleEnabled} />
          ))}
        </div>
      )}
    </div>
  );
}

export default RepoList;
