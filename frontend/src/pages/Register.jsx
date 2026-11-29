import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api.js";
import { home, useSession } from "../session.jsx";

export default function Register() {
  const { remember } = useSession();
  const [form, setForm] = useState({ username: "", password: "", role: "USER", admin_code: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const navigate = useNavigate();
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    try {
      const body = { ...form, admin_code: form.role === "ADMIN" ? form.admin_code : null };
      const { data } = await api("/auth/register", { method: "POST", body });
      remember(data);
      navigate(home(data));
    } catch (err) {
      if (err.body?.error === "USERNAME_TAKEN") setError("That username is taken.");
      else if (err.status === 403) setError("Wrong admin sign-up code.");
      else setError(err.message);
    } finally { setBusy(false); }
  };

  return (
    <div className="auth-page">
      <div className="auth-card">
        <h1>Northwind <span>Outfitters</span></h1>
        <h2>Create an account</h2>
        <form onSubmit={submit}>
          <div className="role-pick">
            {[["USER", "Shopper", "Browse, add to cart, place orders"],
              ["ADMIN", "Admin", "See every order and where it ships from"]].map(([value, title, text]) => (
              <label key={value} className={`role-option ${form.role === value ? "on" : ""}`}>
                <input type="radio" name="role" value={value} checked={form.role === value} onChange={set("role")} />
                <strong>{title}</strong><span>{text}</span>
              </label>
            ))}
          </div>
          <label>Username<input autoFocus value={form.username} onChange={set("username")} autoComplete="username"
            placeholder="3-32 letters, digits, . _ -" /></label>
          <label>Password<input type="password" value={form.password} onChange={set("password")}
            autoComplete="new-password" placeholder="at least 8 characters" /></label>
          {form.role === "ADMIN" && (
            <label>Admin sign-up code<input value={form.admin_code} onChange={set("admin_code")}
              placeholder="ADMIN_SIGNUP_CODE from docker-compose" /></label>
          )}
          {error && <p className="error">{error}</p>}
          <button className="primary wide" disabled={busy}>{busy ? "Creating…" : "Create account"}</button>
        </form>
        <p className="muted center">Already have an account? <Link to="/login">Log in</Link></p>
      </div>
    </div>
  );
}
