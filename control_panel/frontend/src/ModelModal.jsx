import React, { useEffect, useState } from 'react';
import { apiFetch } from './api';
import Modal from './Modal';

const VENDORS = { openai: 'OpenAI', anthropic: 'Anthropic (Claude)' };
const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];

function ModelModal({ onClose, onSaved }) {
  const [ai, setAi] = useState(null);
  const [choice, setChoice] = useState(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    apiFetch('/ai').then(
      (data) => {
        setAi(data);
        setChoice({ provider: data.provider, model: data.model, effort: data.effort });
      },
      (e) => setError(e.message)
    );
  }, []);

  const vendor = ai?.providers.find((p) => p.provider === choice.provider);

  const save = async (e) => {
    e.preventDefault();
    setSaving(true);
    setError('');
    try {
      onSaved(await apiFetch('/ai', { method: 'PUT', json: choice }));
    } catch (err) {
      setError(err.message);
      setSaving(false);
    }
  };

  return (
    <Modal title="AI model" onClose={onClose}>
      <form onSubmit={save}>
        {error && <div className="form-error" role="alert">{error}</div>}
        {!ai && !error && <div className="loading">Loading...</div>}
        {vendor && (
          <>
            <div className="form-group">
              <label htmlFor="ai-provider">Vendor</label>
              <select
                id="ai-provider"
                value={choice.provider}
                onChange={(e) => {
                  const next = ai.providers.find((p) => p.provider === e.target.value);
                  setChoice({ ...choice, provider: next.provider, model: next.default_model });
                }}
              >
                {ai.providers.map((p) => (
                  <option key={p.provider} value={p.provider}>{VENDORS[p.provider] || p.provider}</option>
                ))}
              </select>
              {!vendor.has_key && (
                <small className="hint-warning">
                  Set {vendor.key_variable} in .env and run <strong>docker compose up -d</strong> to use this vendor.
                </small>
              )}
            </div>
            <div className="form-group">
              <label htmlFor="ai-model">Model</label>
              <select id="ai-model" value={choice.model} onChange={(e) => setChoice({ ...choice, model: e.target.value })}>
                {vendor.models.map((m) => (
                  <option key={m.model} value={m.model}>
                    {m.model}{m.input_usd !== null && ` ($${m.input_usd} in, $${m.output_usd} out)`}
                  </option>
                ))}
              </select>
              <small>Prices are USD per million tokens. Other models can be set in config.yaml.</small>
            </div>
            <div className="form-group">
              <label htmlFor="ai-effort">Effort</label>
              <select id="ai-effort" value={choice.effort} onChange={(e) => setChoice({ ...choice, effort: e.target.value })}>
                {EFFORTS.map((level) => <option key={level}>{level}</option>)}
              </select>
              <small>Higher effort thinks longer, and costs more.</small>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={onClose}>Cancel</button>
              <button type="submit" className="btn btn-primary" disabled={saving || !vendor.has_key}>Save</button>
            </div>
          </>
        )}
      </form>
    </Modal>
  );
}

export default ModelModal;
