import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api.js";
import { useSession } from "./session.jsx";

/** Calls the API as the current account. A 401 means the session is gone: forget it, back to login. */
export function useApi() {
  const { user, forget } = useSession();
  return useCallback(async (path, opts = {}) => {
    try {
      return await api(path, { ...opts, token: user?.token });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401 && user) forget(user.username);
      throw e;
    }
  }, [user, forget]);
}

/** Fetch `path` now and every `ms` milliseconds; returns [data, error, reload]. */
export function usePoll(path, ms = 2000, enabled = true) {
  const call = useApi();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const load = useCallback(async () => {
    try { setData((await call(path)).data); setError(null); } catch (e) { setError(e); }
  }, [call, path]);
  useEffect(() => {
    if (!enabled) return undefined;
    load();
    const t = setInterval(load, ms);
    return () => clearInterval(t);
  }, [load, ms, enabled]);
  return [data, error, load];
}

/** Seconds left, counting down locally between server refreshes (the server value is authoritative). */
export function useCountdown(serverSeconds) {
  const [left, setLeft] = useState(serverSeconds);
  const base = useRef({ at: Date.now(), secs: serverSeconds });
  useEffect(() => { base.current = { at: Date.now(), secs: serverSeconds }; setLeft(serverSeconds); }, [serverSeconds]);
  useEffect(() => {
    const t = setInterval(() => {
      const { at, secs } = base.current;
      if (secs != null) setLeft(Math.max(0, Math.round(secs - (Date.now() - at) / 1000)));
    }, 1000);
    return () => clearInterval(t);
  }, []);
  return left;
}

export const mmss = (s) => (s == null ? "" : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`);
