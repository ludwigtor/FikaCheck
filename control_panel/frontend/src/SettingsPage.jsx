import React, { useEffect, useState } from 'react';
import { apiFetch } from './api';

const VENDORS = { openai: 'OpenAI', anthropic: 'Claude (Anthropic)' };
const EFFORTS = [['low', 'Low'], ['medium', 'Medium'], ['high', 'High'], ['xhigh', 'Extra high'], ['max', 'Max']];

function SettingsPage() {
  const [ai, setAi] = useState(null);
  const [choice, setChoice] = useState(null);
  const [error, setError] = useState('');
  const [state, setState] = useState(''); // '', 'saving' or 'saved'

  const show = (data) => {
    setAi(data);
    setChoice({ provider: data.provider, model: data.model, effort: data.effort });
  };
  useEffect(() => {
    apiFetch('/ai').then(show, (e) => setError(e.message));
  }, []);

  const change = (values) => {
    setChoice((c) => ({ ...c, ...values }));
    setState('');
  };

  const save = async (e) => {
    e.preventDefault();
    setState('saving');
    setError('');
    try {
      show(await apiFetch('/ai', { method: 'PUT', json: choice }));
      setState('saved');
    } catch (err) {
      setError(err.message);
      setState('');
    }
  };

  const vendor = ai?.providers.find((p) => p.provider === choice.provider);
  return (
    <>
      <header className="page-head"><h1>Settings</h1></header>
      {error && <p className="form-error" role="alert">{error}</p>}
      {vendor && (
        <form className="settings" onSubmit={save}>
          <h2>AI model</h2>
          <div className="vendors" role="radiogroup" aria-label="Vendor">
            {ai.providers.map((p) => (
              <label key={p.provider}>
                <input
                  type="radio"
                  name="vendor"
                  checked={p.provider === choice.provider}
                  onChange={() => change({ provider: p.provider, model: p.default_model })}
                />
                <span>{VENDORS[p.provider] || p.provider}</span>
                <small>{p.has_key ? 'Key is set' : `Needs ${p.key_variable} in .env`}</small>
              </label>
            ))}
          </div>
          <label className="field">
            <span>Model</span>
            <select value={choice.model} onChange={(e) => change({ model: e.target.value })}>
              {vendor.models.map((m) => <option key={m}>{m}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Effort</span>
            <select value={choice.effort} onChange={(e) => change({ effort: e.target.value })}>
              {EFFORTS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
            <small>Higher effort thinks longer and uses more tokens.</small>
          </label>
          <div className="form-end">
            <button className="button primary" disabled={!vendor.has_key || state === 'saving'}>Save</button>
            {state === 'saved' && <span className="quiet" role="status">Saved. Used from the next review.</span>}
          </div>
          <p className="quiet">Everything else is set in config.yaml.</p>
        </form>
      )}
    </>
  );
}

export default SettingsPage;
