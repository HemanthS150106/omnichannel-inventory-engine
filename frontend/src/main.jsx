import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { home, SessionProvider, useSession } from "./session.jsx";
import { CartProvider } from "./cart.jsx";
import Layout from "./Layout.jsx";
import Login from "./pages/Login.jsx";
import Register from "./pages/Register.jsx";
import Shop from "./pages/Shop.jsx";
import Cart from "./pages/Cart.jsx";
import Orders from "./pages/Orders.jsx";
import OrderDetail from "./pages/OrderDetail.jsx";
import AdminOrders from "./pages/admin/AdminOrders.jsx";
import AdminInventory from "./pages/admin/AdminInventory.jsx";
import AdminData from "./pages/admin/AdminData.jsx";
import AdminLocations from "./pages/admin/AdminLocations.jsx";
import "./styles.css";

function Require({ role, children }) {
  const { user } = useSession();
  if (!user) return <Navigate to="/login" replace />;
  if (role && user.role !== role) return <Navigate to={home(user)} replace />;
  return children;
}

const Shopper = ({ children }) => <Require role="USER">{children}</Require>;

function ShopperCart({ children }) {
  const { user } = useSession();
  if (user?.role !== "USER") return children;
  // Keyed by username: switching account in this tab starts a fresh cart.
  return <CartProvider key={user.username}>{children}</CartProvider>;
}

function App() {
  const { user } = useSession();
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route element={<ShopperCart><Layout /></ShopperCart>}>
        <Route path="/shop" element={<Shopper><Shop /></Shopper>} />
        <Route path="/cart" element={<Shopper><Cart /></Shopper>} />
        <Route path="/orders" element={<Shopper><Orders /></Shopper>} />
        <Route path="/orders/:id" element={<Shopper><OrderDetail /></Shopper>} />
        <Route path="/admin/orders" element={<Require role="ADMIN"><AdminOrders /></Require>} />
        <Route path="/admin/products" element={<Require role="ADMIN"><AdminInventory /></Require>} />
        <Route path="/admin/locations" element={<Require role="ADMIN"><AdminLocations /></Require>} />
        <Route path="/admin/data" element={<Require role="ADMIN"><AdminData /></Require>} />
      </Route>
      <Route path="*" element={<Navigate to={home(user)} replace />} />
    </Routes>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <SessionProvider>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </SessionProvider>
  </React.StrictMode>,
);
