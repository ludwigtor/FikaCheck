import React, { useState, useMemo } from 'react';

const HOURS_PER_PR = 0.2; // 12 min, matches Dashboard estimate

function RepoStats({ repos }) {
  const [sortKey, setSortKey] = useState('prs_reviewed');
  const [sortDir, setSortDir] = useState('desc');

  // Build rows with derived fields
  const rows = useMemo(() => {
    return (repos || []).map((r) => {
      const prs = r.stats?.prs_reviewed ?? 0;
      const issues = r.stats?.issues_found ?? 0;
      return {
        slug: r.slug,
        name: r.name,
        enabled: r.enabled,
        prs_reviewed: prs,
        issues_found: issues,
        hours_saved: +(prs * HOURS_PER_PR).toFixed(1),
      };
    });
  }, [repos]);

  const maxPrs = Math.max(1, ...rows.map((r) => r.prs_reviewed));
  const maxIssues = Math.max(1, ...rows.map((r) => r.issues_found));

  const sorted = useMemo(() => {
    const copy = [...rows];
    copy.sort((a, b) => {
      let av = a[sortKey];
      let bv = b[sortKey];
      // Strings: case-insensitive
      if (typeof av === 'string') av = av.toLowerCase();
      if (typeof bv === 'string') bv = bv.toLowerCase();
      if (av < bv) return sortDir === 'asc' ? -1 : 1;
      if (av > bv) return sortDir === 'asc' ? 1 : -1;
      return 0;
    });
    return copy;
  }, [rows, sortKey, sortDir]);

  const handleSort = (key) => {
    if (sortKey === key) {
      setSortDir(sortDir === 'asc' ? 'desc' : 'asc');
    } else {
      setSortKey(key);
      // Numeric defaults to desc, string to asc
      setSortDir(typeof rows[0]?.[key] === 'string' ? 'asc' : 'desc');
    }
  };

  const arrow = (key) => {
    if (sortKey !== key) return '';
    return sortDir === 'asc' ? ' ▲' : ' ▼';
  };

  if (!rows.length) return null;

  return (
    <div className="repo-stats">
      <h2>Per-Repository Activity (Last 30 Days)</h2>
      <div className="repo-stats-table-wrap">
        <table className="repo-stats-table">
          <thead>
            <tr>
              <th
                className="sortable"
                onClick={() => handleSort('name')}
              >
                Repository{arrow('name')}
              </th>
              <th
                className="sortable num"
                onClick={() => handleSort('prs_reviewed')}
              >
                PRs Reviewed{arrow('prs_reviewed')}
              </th>
              <th
                className="sortable num"
                onClick={() => handleSort('issues_found')}
              >
                Issues Found{arrow('issues_found')}
              </th>
              <th
                className="sortable num"
                onClick={() => handleSort('hours_saved')}
              >
                Hours Saved{arrow('hours_saved')}
              </th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((r) => (
              <tr key={r.slug} className={r.enabled ? '' : 'row-disabled'}>
                <td>
                  <span
                    className={`status-dot ${r.enabled ? 'running' : 'paused'}`}
                  />
                  {r.name}
                </td>
                <td className="num">
                  <div className="bar-cell">
                    <span className="bar-value">{r.prs_reviewed}</span>
                    <div className="bar-track">
                      <div
                        className="bar-fill bar-fill-prs"
                        style={{ width: `${(r.prs_reviewed / maxPrs) * 100}%` }}
                      />
                    </div>
                  </div>
                </td>
                <td className="num">
                  <div className="bar-cell">
                    <span className="bar-value">{r.issues_found}</span>
                    <div className="bar-track">
                      <div
                        className="bar-fill bar-fill-issues"
                        style={{
                          width: `${(r.issues_found / maxIssues) * 100}%`,
                        }}
                      />
                    </div>
                  </div>
                </td>
                <td className="num">{r.hours_saved}h</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default RepoStats;
