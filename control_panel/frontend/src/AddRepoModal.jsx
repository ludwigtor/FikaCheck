import React, { useState, useEffect } from 'react';
import { apiFetch } from './api';
import Modal from './Modal';

function AddRepoModal({ repo, onClose, onSave }) {
  const [formData, setFormData] = useState({
    name: '',
    slug: '',
    provider: 'github',
    ticket_project: '',
    index_branch: 'main',
    enabled: true,
    auto_approve: false,
    custom_prompt: ''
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
        auto_approve: repo.auto_approve ?? false,
        custom_prompt: repo.custom_prompt || ''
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
      const data = await apiFetch('/generate-prompt', { method: 'POST', json: { tech_stack: techStack } });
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

    // Empty means "not set", not an empty text
    onSave({
      ...formData,
      ticket_project: formData.ticket_project.trim() || null,
      custom_prompt: formData.custom_prompt.trim() || null,
      index_branch: formData.index_branch.trim() || 'main'
    });
  };

  return (
    <Modal title={repo ? 'Edit repository' : 'Add repository'} onClose={onClose}>
        <form onSubmit={handleSubmit}>
          <div className="form-group">
            <label htmlFor="repo-name">Repository Name</label>
            <input
              type="text"
              id="repo-name" name="name"
              value={formData.name}
              onChange={handleChange}
              placeholder="e.g., My Web App"
              required
            />
          </div>

          <div className="form-group">
            <label htmlFor="repo-provider">Git Provider *</label>
            <select id="repo-provider" name="provider" value={formData.provider} onChange={handleChange}>
              <option value="github">GitHub</option>
              <option value="gitlab">GitLab</option>
              <option value="bitbucket">Bitbucket</option>
            </select>
            <small>
              Where the repository is hosted. Credentials are configured in .env.
            </small>
          </div>

          <div className="form-group">
            <label htmlFor="repo-slug">Repository Slug *</label>
            <input
              type="text"
              id="repo-slug" name="slug"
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
            <label htmlFor="repo-ticket_project">Ticket Project Key</label>
            <input
              type="text"
              id="repo-ticket_project" name="ticket_project"
              value={formData.ticket_project}
              onChange={handleChange}
              placeholder="e.g., PROJ (optional)"
            />
            <small>
              Optional. Ticket keys like <strong>PROJ-123</strong> are found in PR titles and branches.<br/>
              With a project key here, only tickets from that project are used.
            </small>
          </div>

          <div className="form-group">
            <label htmlFor="repo-index_branch">Index Branch</label>
            <input
              type="text"
              id="repo-index_branch" name="index_branch"
              value={formData.index_branch}
              onChange={handleChange}
              placeholder="main"
            />
            <small>
              Branch used for semantic code search (default: main).<br/>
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
            <label htmlFor="repo-custom_prompt">Custom Review Prompt</label>
            <textarea
              id="repo-custom_prompt" name="custom_prompt"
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
            <label title="Needs a bot account of its own: git hosts refuse approval of your own PRs">
              <input
                type="checkbox"
                name="auto_approve"
                checked={formData.auto_approve}
                onChange={handleChange}
              />
              Approve PRs without critical issues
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
    </Modal>
  );
}

export default AddRepoModal;
