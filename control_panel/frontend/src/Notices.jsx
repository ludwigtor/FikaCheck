import React from 'react';

// What is wrong right now
function Notices({ error, problems = [] }) {
  if (!error && !problems.length) return null;
  return (
    <div className="notices" role="alert">
      {error && <p>{error}</p>}
      {problems.map((p) => (
        <p key={p.key}>
          {p.message}
          {p.since && <span className="quiet"> Since {new Date(p.since).toLocaleString('en-GB')}.</span>}
        </p>
      ))}
    </div>
  );
}

export default Notices;
