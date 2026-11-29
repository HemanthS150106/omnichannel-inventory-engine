import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api.js";
import { home, useSession } from "../session.jsx";

export default function Login() {
  const { user, accounts, use, remember, forget } = useSession();
  const [form, setForm] = useState({ username: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const navigate = useNavigate();

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    try {
      const { data } = await api("/auth/login", { method: "POST", body: form });
      remember(data);
      navigate(home(data));
    } catch (err) {
      setError(err.status === 401 ? "Wrong username or password." : err.message);
    } finally { setBusy(false); }
  };

  const others = accounts.filter((a) => a.username !== user?.username);

  return (
    <div className="auth-page">
      <div className="auth-card">
        <h1>Northwind <span>Outfitters</span></h1>
        <h2>Log in</h2>
        <form onSubmit={submit}>
          <label>Username<input autoFocus value={form.username} autoComplete="username"
            onChange={(e) => setForm({ ...form, username: e.target.value })} /></label>
          <label>Password<input type="password" value={form.password} autoComplete="current-password"
            onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
          {error && <p className="error">{error}</p>}
          <button className="primary wide" disabled={busy}>{busy ? "Logging in…" : "Log in"}</button>
        </form>
        <p className="muted center">New here? <Link to="/register">Create an account</Link></p>

        {others.length > 0 && (
          <div className="saved">
            <div className="saved-title">Accounts on this device</div>
            <p className="muted small">Each browser tab can use a different account, so you can test several users side by side.</p>
            {others.map((a) => (
              <div key={a.username} className="saved-row">
                <button className="link" onClick={() => { use(a.username); navigate(home(a)); }}>
                  Continue as <strong>{a.username}</strong> <span className="muted">({a.role === "ADMIN" ? "admin" : "shopper"})</span>
                </button>
                <button className="link muted" onClick={() => forget(a.username)}>remove</button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
