import React from 'react';

// Name ........ number, like on a café menu
function MenuList({ title, rows }) {
  if (!rows.length) return null;
  return (
    <section className="menu-list">
      <h2>{title}</h2>
      <dl>
        {rows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

export default MenuList;
