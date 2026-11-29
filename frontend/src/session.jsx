import { createContext, useCallback, useContext, useMemo, useState } from "react";

/*
 * Several accounts on one laptop:
 *  - every account you log in to is remembered in localStorage (shared by all tabs), like an account picker;
 *  - which account THIS tab is using lives in sessionStorage (per tab).
 * So tab 1 can be "alice", tab 2 "bob" and tab 3 the admin, all at once, and a new tab offers
 * "continue as ..." for any saved account.
 */
const ACCOUNTS = "accounts";
const ACTIVE = "activeAccount";

const readAccounts = () => JSON.parse(localStorage.getItem(ACCOUNTS) || "{}");
const writeAccounts = (a) => localStorage.setItem(ACCOUNTS, JSON.stringify(a));

const SessionContext = createContext(null);

export function SessionProvider({ children }) {
  const [accounts, setAccounts] = useState(readAccounts);
  const [active, setActive] = useState(() => sessionStorage.getItem(ACTIVE));

  const user = active && accounts[active] ? accounts[active] : null;

  const use = useCallback((username) => {
    if (username) sessionStorage.setItem(ACTIVE, username);
    else sessionStorage.removeItem(ACTIVE);
    setActive(username);
  }, []);

  const remember = useCallback((login) => {
    const next = { ...readAccounts(), [login.username]: { username: login.username, role: login.role, token: login.token } };
    writeAccounts(next);
    setAccounts(next);
    use(login.username);
  }, [use]);

  const forget = useCallback((username) => {
    const next = { ...readAccounts() };
    delete next[username];
    writeAccounts(next);
    setAccounts(next);
    if (username === sessionStorage.getItem(ACTIVE)) use(null);
  }, [use]);

  const value = useMemo(() => ({ user, accounts: Object.values(accounts), use, remember, forget }),
    [user, accounts, use, remember, forget]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export const home = (user) => (!user ? "/login" : user.role === "ADMIN" ? "/admin/orders" : "/shop");

export const useSession = () => useContext(SessionContext);
