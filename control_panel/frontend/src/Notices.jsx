import React from 'react';

const money = (usd) => `$${Number(usd).toFixed(2)}`;

function BudgetBar({ label, spent, limit }) {
  const share = limit > 0 ? Math.min(1, spent / limit) : 1;
  return (
    <div className="budget-bar">
      <span>{label}</span>
      <div className="bar-track">
        <div className={`bar-fill ${share >= 1 ? 'bar-full' : ''}`} style={{ width: `${share * 100}%` }} />
      </div>
      <span className="budget-numbers">{money(spent)} of {money(limit)}</span>
    </div>
  );
}

// What is wrong right now, and how much of the budget is left
function Notices({ status }) {
  if (!status) return null;
  const { problems = [], budget } = status;
  const limits = budget && [
    ['This month', budget.spent_month_usd, budget.monthly_usd],
    ['Today', budget.spent_today_usd, budget.daily_usd],
  ].filter(([, , limit]) => limit !== null && limit !== undefined);

  return (
    <>
      {problems.length > 0 && (
        <div className="problems" role="alert">
          <strong>Needs attention</strong>
          <ul>
            {problems.map((p) => (
              <li key={p.key}>
                {p.message}
                {p.since && <span className="since"> since {new Date(p.since).toLocaleString()}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {limits?.length > 0 && (
        <div className="budget" aria-label="Budget">
          {limits.map(([label, spent, limit]) => (
            <BudgetBar key={label} label={label} spent={spent} limit={limit} />
          ))}
        </div>
      )}
    </>
  );
}

export default Notices;
