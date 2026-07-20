import React, { useState, useEffect } from 'react';
import { apiFetch } from './api';

function AddRepoModal({ repo, onClose, onSave }) {
  const [formData, setFormData] = useState({
    name: '',
    slug: '',
    provider: 'github',
    ticket_project: '',
    index_branch: 'main',
    enabled: true,
    custom_prompt: '',
    review_rules: ['security', 'bugs', 'performance']
  });

  const [techStack, setTechStack] = useState('');
  const [generating, setGenerating] = useState(false);

  // Load existing repo data if editing
  useEffect(() => {
    if (repo) {
      setFormData({
        name: repo.name || '',
        slug: repo.slug || '',
        provider: repo.provider || 'github',
        ticket_project: repo.ticket_project || '',
        index_branch: repo.index_branch || 'main',
        enabled: repo.enabled ?? true,
        custom_prompt: repo.custom_prompt || '',
        review_rules: repo.review_rules || ['security', 'bugs', 'performance']
      });
    }
  }, [repo]);

  const handleChange = (e) => {
    const { name, value, type, checked } = e.target;
    setFormData(prev => ({
      ...prev,
      [name]: type === 'checkbox' ? checked : value
    }));
  };

  const handleGeneratePrompt = async () => {
    if (!techStack.trim()) {
      alert('Please enter a tech stack first');
      return;
    }

    setGenerating(true);
    try {
      const response = await apiFetch('/generate-prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tech_stack: techStack })
      });

      const data = await response.json();
      setFormData(prev => ({
        ...prev,
        custom_prompt: data.custom_prompt
      }));
    } catch (error) {
      alert(`Failed to generate prompt: ${error.message}`);
      console.error(error);
    } finally {
      setGenerating(false);
    }
  };

  const handleSubmit = (e) => {
    e.preventDefault();

    // Validation
    if (!formData.slug) {
      alert('Please fill in all required fields');
      return;
    }

    onSave(formData);
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>{repo ? 'Edit Repository' : 'Add New Repository'}</h2>
          <button className="modal-close" onClick={onClose}>×</button>
        </div>

        <form onSubmit={handleSubmit}>
          <div className="form-group">
            <label>Repository Name</label>
            <input
              type="text"
              name="name"
              value={formData.name}
              onChange={handleChange}
              placeholder="e.g., My Web App"
              required
            />
          </div>

          <div className="form-group">
            <label>Git Provider *</label>
            <select name="provider" value={formData.provider} onChange={handleChange}>
              <option value="github">GitHub</option>
              <option value="gitlab">GitLab</option>
              <option value="bitbucket">Bitbucket</option>
            </select>
            <small>
              Where the repository is hosted. Credentials are configured in .env.
            </small>
          </div>

          <div className="form-group">
            <label>Repository Slug *</label>
            <input
              type="text"
              name="slug"
              value={formData.slug}
              onChange={handleChange}
              placeholder={
                formData.provider === 'github' ? 'e.g., owner/my-repo'
                : formData.provider === 'gitlab' ? 'e.g., group/my-project'
                : 'e.g., my-repo'
              }
              required
              disabled={!!repo}
            />
            <small>
              {formData.provider === 'github' ? (
                <>GitHub: use <strong>owner/repo</strong>, or just <strong>repo</strong> if a default owner is configured</>
              ) : formData.provider === 'gitlab' ? (
                <>GitLab: use the project path <strong>group/project</strong> (subgroups work), or just <strong>project</strong> if a default namespace is configured</>
              ) : (
                <>Bitbucket repository slug within your workspace</>
              )}
              <br />Cannot be changed after creation.
            </small>
          </div>

          <div className="form-group">
            <label>Ticket Project Key</label>
            <input
              type="text"
              name="ticket_project"
              value={formData.ticket_project}
              onChange={handleChange}
              placeholder="e.g., PROJ (optional)"
            />
            <small>
              Optional — issue tracker project key, shown for reference.<br/>
              Ticket keys like <strong>PROJ-123</strong> are auto-detected from PR titles and branches.
            </small>
          </div>

          <div className="form-group">
            <label>Index Branch</label>
            <input
              type="text"
              name="index_branch"
              value={formData.index_branch}
              onChange={handleChange}
              placeholder="main"
            />
            <small>
              Branch to index for codebase-aware reviews (default: main).<br/>
              Use <strong>develop</strong> or <strong>master</strong> if that's your main line.
            </small>
          </div>

          <div className="form-group">
            <label>Tech Stack</label>
            <input
              type="text"
              value={techStack}
              onChange={(e) => setTechStack(e.target.value)}
              placeholder="e.g., TypeScript, React, Node.js, PostgreSQL"
            />
            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleGeneratePrompt}
              disabled={generating || !techStack.trim()}
            >
              {generating ? '🔄 Generating...' : '🪄 Generate Custom Prompt'}
            </button>
          </div>

          <div className="form-group">
            <label>Custom Review Prompt</label>
            <textarea
              name="custom_prompt"
              value={formData.custom_prompt}
              onChange={handleChange}
              rows={12}
              placeholder="Click 'Generate Custom Prompt' or write your own..."
            />
            <small>
              Optional — leave empty to use the built-in default review prompt.
            </small>
          </div>

          <div className="form-group-inline">
            <label>
              <input
                type="checkbox"
                name="enabled"
                checked={formData.enabled}
                onChange={handleChange}
              />
              Enabled
            </label>
          </div>

          <div className="modal-footer">
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary">
              {repo ? 'Update Repository' : 'Add Repository'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export default AddRepoModal;
