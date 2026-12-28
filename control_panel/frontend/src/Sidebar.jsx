import React from 'react';

const LINKS = [['reviews', 'Reviews'], ['repositories', 'Repositories'], ['settings', 'Settings']];

function Sidebar({ page, onPage, paused, onToggle, theme, onTheme }) {
  return (
    <aside className="sidebar">
      <div className="brand">
        <img src="/logo.png" alt="" />
        <span>FikaCheck</span>
      </div>
      <nav aria-label="Pages">
        {LINKS.map(([name, label]) => (
          <a
            key={name}
            href={`#${name}`}
            aria-current={page === name ? 'page' : undefined}
            onClick={(e) => { e.preventDefault(); onPage(name); }}
          >
            {label}
          </a>
        ))}
      </nav>
      <div className="sidebar-foot">
        {paused !== undefined && (
          <div className="engine">
            <p>{paused ? 'On a break. No pull requests are being reviewed.' : 'Watching for new commits.'}</p>
            <button className={paused ? 'button primary' : 'button'} onClick={onToggle}>
              {paused ? 'Start reviewing' : 'Pause'}
            </button>
          </div>
        )}
        <button className="text-button" onClick={onTheme}>
          {theme === 'dark' ? 'Light theme' : 'Dark theme'}
        </button>
      </div>
    </aside>
  );
}

export default Sidebar;
