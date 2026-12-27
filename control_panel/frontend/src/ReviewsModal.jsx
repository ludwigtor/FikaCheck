import React, { useEffect, useState } from 'react';
import { apiFetch } from './api';
import Modal from './Modal';

const ICONS = { critical: '🔴', warning: '🟡', info: '🔵' };

function Outcome({ review }) {
  if (!review.ok) return <span className="outcome-failed">Failed</span>;
  const found = Object.entries(ICONS).filter(([key]) => review.findings[`severity:${key}`]);
  if (found.length) return found.map(([key, icon]) => `${icon} ${review.findings[`severity:${key}`]}`).join('  ');
  return review.comments ? `${review.comments} comments` : '✅ Clean';
}

// Individual reviews, for one repository or all of them
function ReviewsModal({ repo, days, onClose }) {
  const [reviews, setReviews] = useState(null);
  const [error, setError] = useState('');
  const slug = repo?.slug;

  useEffect(() => {
    const query = new URLSearchParams({ days, ...(slug && { repo: slug }) });
    apiFetch(`/reviews?${query}`).then(setReviews, (e) => setError(e.message));
  }, [slug, days]);

  return (
    <Modal title={repo ? `Reviews in ${repo.name}` : 'Reviews'} onClose={onClose}>
      <div className="modal-body">
        {error && <div className="form-error" role="alert">{error}</div>}
        {!reviews && !error && <div className="loading">Loading...</div>}
        {reviews?.length === 0 && <div className="empty-state">No reviews in this period.</div>}
        {reviews?.length > 0 && (
          <ul className="review-list">
            {reviews.map((r, i) => (
              <li key={`${r.timestamp}-${i}`}>
                <div>
                  {r.url
                    ? <a href={r.url} target="_blank" rel="noreferrer">#{r.pr_id} {r.title}</a>
                    : <span>#{r.pr_id} {r.title}</span>}
                  <small>
                    {[!repo && r.repo, r.commit, r.model, r.timestamp && new Date(r.timestamp).toLocaleString()]
                      .filter(Boolean).join(' · ')}
                  </small>
                </div>
                <span className="outcome"><Outcome review={r} /></span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Modal>
  );
}

export default ReviewsModal;
