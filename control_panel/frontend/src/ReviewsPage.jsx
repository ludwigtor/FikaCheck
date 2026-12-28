import React, { useEffect, useState } from 'react';
import { apiFetch } from './api';
import MenuList from './MenuList';

const SEVERITIES = ['critical', 'warning', 'info'];
const PAGE_SIZE = 40;

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1).replace('-', ' ');

export function groupByDay(reviews, now = new Date()) {
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  const groups = [];
  for (const review of reviews) {
    const date = new Date(review.timestamp);
    const key = date.toDateString();
    if (groups.at(-1)?.key !== key) {
      const label =
        key === now.toDateString() ? 'Today'
        : key === yesterday.toDateString() ? 'Yesterday'
        : date.toLocaleDateString('en-GB', {
            weekday: 'long', day: 'numeric', month: 'long',
            ...(date.getFullYear() !== now.getFullYear() && { year: 'numeric' }),
          }).replace(',', '');
      groups.push({ key, label, reviews: [] });
    }
    groups.at(-1).reviews.push(review);
  }
  return groups;
}

function Outcome({ review }) {
  if (!review.ok) return <span className="outcome failed">Failed</span>;
  const found = SEVERITIES.filter((s) => review.findings[`severity:${s}`]);
  if (found.length) {
    return (
      <span className="outcome">
        {found.map((s) => {
          const count = review.findings[`severity:${s}`];
          return <span key={s} className={s}>{s === 'warning' ? plural(count, s) : `${count} ${s}`}</span>;
        })}
      </span>
    );
  }
  // Entries from version 1 only know the number of comments
  return review.comments
    ? <span className="outcome">{plural(review.comments, 'comment')}</span>
    : <span className="outcome clean">Clean</span>;
}

function ReviewsPage({ totals, repos, refresh, days, onDays, repo, onRepo, onAddRepo }) {
  const [reviews, setReviews] = useState(null);
  const [error, setError] = useState('');
  const [onlyFindings, setOnlyFindings] = useState(false);
  const [shown, setShown] = useState(PAGE_SIZE);

  useEffect(() => {
    let current = true; // an answer to an earlier choice must not win
    const query = new URLSearchParams({ days, limit: 500, ...(repo && { repo }) });
    apiFetch(`/reviews?${query}`).then(
      (list) => { if (current) { setReviews(list); setError(''); } },
      (e) => { if (current) setError(e.message); }
    );
    return () => { current = false; };
  }, [days, repo, refresh]);

  useEffect(() => { setShown(PAGE_SIZE); }, [days, repo, onlyFindings]);

  const list = (reviews || []).filter((r) => !onlyFindings || !r.ok || r.comments > 0);
  const names = Object.fromEntries(repos.map((r) => [r.slug, r.name || r.slug]));
  const severities = SEVERITIES
    .filter((s) => totals.by_severity?.[s])
    .map((s) => [capital(s), totals.by_severity[s]]);
  const categories = Object.entries(totals.by_category || {})
    .sort((a, b) => b[1] - a[1])
    .map(([name, count]) => [capital(name), count]);

  return (
    <>
      <header className="page-head">
        <h1>
          {totals.prs_reviewed
            ? <>{plural(totals.prs_reviewed, 'pull request')} reviewed, {plural(totals.issues_found, 'issue')} found.</>
            : 'Nothing reviewed yet.'}
        </h1>
        <div className="choice" role="group" aria-label="Period">
          <button aria-pressed={days === 30} onClick={() => onDays(30)}>30 days</button>
          <button aria-pressed={days === 0} onClick={() => onDays(0)}>All time</button>
        </div>
      </header>

      <div className="with-aside">
        <section aria-label="Reviews">
          <div className="filters">
            <select aria-label="Repository" value={repo} onChange={(e) => onRepo(e.target.value)}>
              <option value="">All repositories</option>
              {repos.map((r) => <option key={r.slug} value={r.slug}>{r.name || r.slug}</option>)}
            </select>
            <label className="check">
              <input type="checkbox" checked={onlyFindings} onChange={(e) => setOnlyFindings(e.target.checked)} />
              Only with findings
            </label>
          </div>

          {error && <p className="form-error" role="alert">{error}</p>}
          {reviews && !list.length && (
            repos.length
              ? <p className="quiet">No reviews to show for this choice.</p>
              : <p className="quiet">
                  Start by <button className="text-button" onClick={onAddRepo}>adding a repository</button>.
                </p>
          )}
          {groupByDay(list.slice(0, shown)).map((day) => (
            <div className="day" key={day.key}>
              <h2>{day.label}</h2>
              <ol>
                {day.reviews.map((r, i) => (
                  <li key={`${r.timestamp}-${i}`}>
                    <time dateTime={r.timestamp}>
                      {new Date(r.timestamp).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}
                    </time>
                    <div>
                      {r.url
                        ? <a href={r.url} target="_blank" rel="noreferrer">{r.title || `#${r.pr_id}`}</a>
                        : <span>{r.title || `#${r.pr_id}`}</span>}
                      <p className="quiet">{names[r.repo] || r.repo} #{r.pr_id}{r.model && `, ${r.model}`}</p>
                    </div>
                    <Outcome review={r} />
                  </li>
                ))}
              </ol>
            </div>
          ))}
          {list.length > shown && (
            <button className="button" onClick={() => setShown(shown + PAGE_SIZE)}>Show more</button>
          )}
        </section>

        <aside className="tally" aria-label="Totals">
          <MenuList title="Severity" rows={severities} />
          <MenuList title="Kind" rows={categories} />
          {totals.hours_saved_estimate > 0 && (
            <p className="quiet">
              Reading the same changes by hand would take around {totals.hours_saved_estimate} hours,
              at 400 lines an hour.
            </p>
          )}
        </aside>
      </div>
    </>
  );
}

export default ReviewsPage;
