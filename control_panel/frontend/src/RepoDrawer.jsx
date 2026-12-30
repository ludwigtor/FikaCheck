import React, { useEffect, useRef, useState } from 'react';
import { apiFetch } from './api';

const SLUG_HINTS = {
  github: 'owner/repo',
  gitlab: 'group/project, subgroups included',
  bitbucket: 'the name in your workspace',
};

// Keeps the keyboard inside the dialog, and gives focus back when it closes
function useDialogFocus(dialog) {
  const [opener] = useState(() => document.activeElement);
  useEffect(() => {
    (dialog.current.querySelector('[data-autofocus]') || dialog.current).focus();
    const onTab = (e) => {
      if (e.key !== 'Tab' || !dialog.current) return;
      const fields = [...dialog.current.querySelectorAll('button, input, select, textarea')].filter((f) => !f.disabled);
      const at = fields.indexOf(document.activeElement);
      const next = e.shiftKey ? (at <= 0 && fields.at(-1)) : ((at < 0 || at === fields.length - 1) && fields[0]);
      if (next) {
        e.preventDefault();
        next.focus();
      }
    };
    window.addEventListener('keydown', onTab);
    return () => {
      window.removeEventListener('keydown', onTab);
      opener?.focus?.();
    };
  }, [dialog, opener]);
}

function RepoDrawer({ repo, onClose, onSave, onRemove }) {
  const isNew = !repo.slug;
  const [values, setValues] = useState({
    name: repo.name || '',
    slug: repo.slug || '',
    provider: repo.provider || 'github',
    ticket_project: repo.ticket_project || '',
    index_branch: repo.index_branch || 'main',
    auto_approve: repo.auto_approve ?? false,
    custom_prompt: repo.custom_prompt || '',
  });
  const [stack, setStack] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const dialog = useRef(null);
  useDialogFocus(dialog);

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const field = (name) => ({
    value: values[name],
    onChange: (e) => setValues((v) => ({ ...v, [name]: e.target.value })),
  });

  // Runs one of the buttons, and shows what went wrong next to it
  const attempt = async (what, action) => {
    setBusy(what);
    setError('');
    try {
      await action();
    } catch (e) {
      setError(e.message);
    }
    setBusy('');
  };

  const submit = (e) => {
    e.preventDefault();
    attempt('save', () => onSave({
      ...values,
      ...(isNew && { enabled: true }),
      // Empty means "not set", not an empty text
      ticket_project: values.ticket_project.trim() || null,
      custom_prompt: values.custom_prompt.trim() || null,
      index_branch: values.index_branch.trim() || 'main',
    }));
  };

  const writePrompt = () => attempt('prompt', async () => {
    const { custom_prompt } = await apiFetch('/generate-prompt', { method: 'POST', json: { tech_stack: stack } });
    setValues((v) => ({ ...v, custom_prompt }));
  });

  const remove = () => {
    if (window.confirm(`Remove ${repo.slug} from FikaCheck? The repository itself is not touched.`)) {
      attempt('remove', onRemove);
    }
  };

  const title = isNew ? 'Add repository' : `Edit ${repo.name || repo.slug}`;
  return (
    <div className="drawer-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="drawer" role="dialog" aria-modal="true" aria-label={title} onSubmit={submit} ref={dialog} tabIndex={-1}>
        <header>
          <h2>{title}</h2>
          <button type="button" className="text-button" onClick={onClose}>Close</button>
        </header>

        <div className="drawer-body">
          <label className="field">
            <span>Host</span>
            <select {...field('provider')}>
              <option value="github">GitHub</option>
              <option value="gitlab">GitLab</option>
              <option value="bitbucket">Bitbucket</option>
            </select>
          </label>
          <label className="field">
            <span>Path</span>
            <input {...field('slug')} required disabled={!isNew} data-autofocus={isNew || undefined} />
            <small>{isNew ? `For example ${SLUG_HINTS[values.provider]}` : 'To change it, add the repository again.'}</small>
          </label>
          <label className="field">
            <span>Display name</span>
            <input {...field('name')} required />
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={values.auto_approve}
              onChange={(e) => setValues((v) => ({ ...v, auto_approve: e.target.checked }))}
            />
            Approve pull requests without critical issues
          </label>

          <fieldset>
            <legend>Review instructions</legend>
            <label className="field">
              <span>Instructions</span>
              <textarea {...field('custom_prompt')} rows={8} />
              <small>Leave empty for the built-in ones.</small>
            </label>
            <label className="field">
              <span>Or have them written for a tech stack</span>
              <span className="joined">
                <input value={stack} onChange={(e) => setStack(e.target.value)} placeholder="Python, Django, PostgreSQL" />
                <button type="button" className="button" disabled={!!busy || !stack.trim()} onClick={writePrompt}>
                  {busy === 'prompt' ? 'Writing...' : 'Write'}
                </button>
              </span>
            </label>
          </fieldset>

          <fieldset>
            <legend>Optional</legend>
            <label className="field">
              <span>Jira project</span>
              <input {...field('ticket_project')} placeholder="PROJ" />
              <small>Only look for tickets from this project.</small>
            </label>
            <label className="field">
              <span>Branch for semantic search</span>
              <input {...field('index_branch')} />
            </label>
          </fieldset>
        </div>

        <footer>
          {error && <p className="form-error" role="alert">{error}</p>}
          <button className="button primary" disabled={!!busy}>{isNew ? 'Add' : 'Save'}</button>
          {!isNew && (
            <button type="button" className="text-button danger" disabled={!!busy} onClick={remove}>Remove</button>
          )}
        </footer>
      </form>
    </div>
  );
}

export default RepoDrawer;
