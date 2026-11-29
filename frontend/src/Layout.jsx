import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { api } from "./api.js";
import { useCart } from "./cart.jsx";
import { mmss, useCountdown } from "./hooks.js";
import { home, useSession } from "./session.jsx";

function CartLink() {
  const { count, cart } = useCart();
  const left = useCountdown(cart.seconds_left);
  return (
    <NavLink to="/cart" className="nav-link cart-link">
      Cart <span className="badge">{count}</span>
      {count > 0 && <span className="hold" title="Items are held for you while you are active">held {mmss(left)}</span>}
    </NavLink>
  );
}

function AccountMenu() {
  const { user, accounts, use, forget } = useSession();
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const navigate = useNavigate();
  useEffect(() => {
    const close = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);

  const switchTo = (a) => { use(a.username); setOpen(false); navigate(home(a)); };
  const logout = async () => {
    await api("/auth/logout", { method: "POST", token: user.token }).catch(() => {});
    forget(user.username);
    navigate("/login");
  };

  return (
    <div className="account" ref={ref}>
      <button className="account-btn" onClick={() => setOpen(!open)}>
        <span className="avatar">{user.username[0].toUpperCase()}</span>
        {user.username}
        <span className={`role role-${user.role}`}>{user.role === "ADMIN" ? "Admin" : "Shopper"}</span>
      </button>
      {open && (
        <div className="menu">
          <div className="menu-title">Switch account in this tab</div>
          {accounts.filter((a) => a.username !== user.username).map((a) => (
            <button key={a.username} className="menu-item" onClick={() => switchTo(a)}>
              {a.username} <span className="muted">{a.role === "ADMIN" ? "admin" : "shopper"}</span>
            </button>
          ))}
          <button className="menu-item" onClick={() => { setOpen(false); navigate("/login"); }}>+ Add another account</button>
          <hr />
          <button className="menu-item danger" onClick={logout}>Log out {user.username}</button>
        </div>
      )}
    </div>
  );
}

export default function Layout() {
  const { user } = useSession();
  const admin = user?.role === "ADMIN";
  return (
    <>
      <header className="topbar">
        <div className="brand">Northwind <span>Outfitters</span>{admin && <em> · Admin</em>}</div>
        <nav>
          {user && !admin && <>
            <NavLink to="/shop" className="nav-link">Shop</NavLink>
            <NavLink to="/orders" className="nav-link">My orders</NavLink>
            <CartLink />
          </>}
          {admin && <>
            <NavLink to="/admin/orders" className="nav-link">Orders</NavLink>
            <NavLink to="/admin/products" className="nav-link">Products</NavLink>
            <NavLink to="/admin/locations" className="nav-link">Locations</NavLink>
            <NavLink to="/admin/data" className="nav-link">Demo data</NavLink>
          </>}
        </nav>
        {user && <AccountMenu />}
      </header>
      <main className="page"><Outlet /></main>
    </>
  );
}
