import React, { useState } from 'react';

const COLLAPSED = 5;
const COLUMNS = [
  ['name', 'Repository'],
  ['prs_reviewed', 'PRs reviewed'],
  ['issues_found', 'Issues found'],
  ['hours_saved_estimate', 'Hours saved'],
];

export function sortRows(rows, key, direction) {
  const sign = direction === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) =>
    typeof a[key] === 'string'
      ? sign * a[key].localeCompare(b[key], undefined, { sensitivity: 'base' })
      : sign * (a[key] - b[key])
  );
}

function Activity({ repos, onShowReviews }) {
  const [sort, setSort] = useState({ key: 'prs_reviewed', direction: 'desc' });
  const [expanded, setExpanded] = useState(false);

  if (!repos.length) return null;
  const rows = repos.map((r) => ({
    slug: r.slug,
    name: r.name || r.slug,
    enabled: r.enabled,
    prs_reviewed: r.stats?.prs_reviewed ?? 0,
    issues_found: r.stats?.issues_found ?? 0,
    hours_saved_estimate: r.stats?.hours_saved_estimate ?? 0,
  }));
  const most = (key) => Math.max(1, ...rows.map((r) => r[key]));
  const sorted = sortRows(rows, sort.key, sort.direction);
  const visible = expanded ? sorted : sorted.slice(0, COLLAPSED);

  const handleSort = (key) =>
    setSort((s) => ({
      key,
      direction: s.key === key ? (s.direction === 'asc' ? 'desc' : 'asc') : key === 'name' ? 'asc' : 'desc',
    }));

  return (
    <div className="activity">
      <h2>Activity per repository</h2>
      <div className="activity-table-wrap">
        <table className="activity-table">
          <thead>
            <tr>
              {COLUMNS.map(([key, label]) => (
                <th
                  key={key}
                  className={key === 'name' ? '' : 'num'}
                  aria-sort={sort.key === key ? (sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}
                >
                  <button onClick={() => handleSort(key)}>
                    {label}{sort.key === key && (sort.direction === 'asc' ? ' ▲' : ' ▼')}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => (
              <tr key={r.slug} className={r.enabled ? '' : 'row-disabled'}>
                <td>
                  <span className={`status-dot ${r.enabled ? 'running' : 'paused'}`} />
                  <button className="link" onClick={() => onShowReviews(r)}>{r.name}</button>
                </td>
                {['prs_reviewed', 'issues_found'].map((key) => (
                  <td className="num" key={key}>
                    <div className="bar-cell">
                      <span className="bar-value">{r[key]}</span>
                      <div className="bar-track">
                        <div
                          className={`bar-fill ${key === 'issues_found' ? 'bar-fill-issues' : ''}`}
                          style={{ width: `${(r[key] / most(key)) * 100}%` }}
                        />
                      </div>
                    </div>
                  </td>
                ))}
                <td className="num">{r.hours_saved_estimate}h</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > COLLAPSED && (
        <button className="btn btn-sm show-more" onClick={() => setExpanded(!expanded)}>
          {expanded ? 'Show fewer' : `Show all ${rows.length}`}
        </button>
      )}
    </div>
  );
}

export default Activity;
