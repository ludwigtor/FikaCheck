import React from 'react';

const SEVERITIES = [['critical', '🔴 Critical'], ['warning', '🟡 Warning'], ['info', '🔵 Info']];

function Breakdown({ title, rows }) {
  const total = rows.reduce((sum, [, count]) => sum + count, 0);
  if (!total) return null;
  return (
    <div className="breakdown">
      <h3>{title}</h3>
      {rows.map(([label, count]) => (
        <div className="breakdown-row" key={label}>
          <span>{label}</span>
          <div className="bar-track">
            <div className="bar-fill" style={{ width: `${(count / total) * 100}%` }} />
          </div>
          <span className="bar-value">{count}</span>
        </div>
      ))}
    </div>
  );
}

function Dashboard({ stats, days, onDays, onShowReviews }) {
  if (!stats) return null;
  const severities = SEVERITIES
    .map(([key, label]) => [label, stats.by_severity?.[key] || 0])
    .filter(([, count]) => count);
  const categories = Object.entries(stats.by_category || {}).sort((a, b) => b[1] - a[1]);

  return (
    <div className="dashboard">
      <div className="section-header">
        <h2>{days ? `Last ${days} days` : 'All time'}</h2>
        <div className="segmented">
          <button className={days ? 'active' : ''} aria-pressed={!!days} onClick={() => onDays(30)}>30 days</button>
          <button className={days ? '' : 'active'} aria-pressed={!days} onClick={() => onDays(0)}>All time</button>
        </div>
      </div>
      <div className="stats-grid">
        <button className="stat-card" onClick={onShowReviews} title="Show the reviews">
          <span className="stat-value">{stats.prs_reviewed}</span>
          <span className="stat-label">📊 PRs reviewed</span>
        </button>
        <button className="stat-card" onClick={onShowReviews} title="Show the reviews">
          <span className="stat-value">{stats.issues_found}</span>
          <span className="stat-label">🐛 Issues found</span>
        </button>
        <div className="stat-card">
          <span className="stat-value">{stats.hours_saved_estimate}h</span>
          <span className="stat-label">⏱️ Hours saved*</span>
        </div>
      </div>
      {(severities.length > 0 || categories.length > 0) && (
        <div className="breakdowns">
          <Breakdown title="By severity" rows={severities} />
          <Breakdown title="By category" rows={categories} />
        </div>
      )}
      <div className="stat-note">
        *Estimated from the size of each change: 400 lines per hour, 2 to 60 minutes per review
      </div>
    </div>
  );
}

export default Dashboard;
