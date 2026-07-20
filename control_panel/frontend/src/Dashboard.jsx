import React from 'react';

function Dashboard({ stats }) {
  if (!stats) return null;

  return (
    <div className="dashboard">
      <h2>Last 30 Days</h2>
      <div className="stats-grid">
        <div className="stat-card">
          <div className="stat-value">{stats.prs_reviewed}</div>
          <div className="stat-label">📊 PRs Reviewed</div>
        </div>

        <div className="stat-card">
          <div className="stat-value">{stats.issues_found}</div>
          <div className="stat-label">🐛 Issues Found</div>
        </div>

        <div className="stat-card">
          <div className="stat-value">{stats.hours_saved_estimate}h</div>
          <div className="stat-label">⏱️ Hours Saved*</div>
        </div>
      </div>
      <div className="stat-note">*Estimated: 12min avg review time per PR</div>
    </div>
  );
}

export default Dashboard;
