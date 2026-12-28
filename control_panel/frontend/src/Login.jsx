import React, { useState } from 'react';

function Login({ onUnlock }) {
  const [password, setPassword] = useState('');
  const [failed, setFailed] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setFailed(false);
    if (!(await onUnlock(password.trim()))) setFailed(true);
  };

  return (
    <form className="login" onSubmit={submit}>
      <img src="/logo.png" alt="" />
      <h1>FikaCheck</h1>
      <label className="field">
        <span>Password</span>
        <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus />
      </label>
      {failed && <p className="form-error" role="alert">That password is not right.</p>}
      <button className="button primary">Open the panel</button>
    </form>
  );
}

export default Login;
