"use client";
import { useCallback, useEffect, useState } from "react";

export const API = process.env.NEXT_PUBLIC_API ?? (typeof window === "undefined" ? "http://localhost:8000" : `${window.location.protocol}//${window.location.hostname}:8000`);
export const SESSION_EXPIRED = "orbit:session-expired";
let csrfToken = "";

export function setCsrfToken(token: string) { csrfToken = token; }

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const requestCsrf = csrfToken;
  const r = await fetch(API + path, {
    cache: "no-store",
    credentials: "include",
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", ...(body === undefined ? {} : { "X-CSRF-Token": requestCsrf }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) {
    if (r.status === 401 && path !== "/api/auth/login" && requestCsrf === csrfToken && typeof window !== "undefined") {
      window.dispatchEvent(new Event(SESSION_EXPIRED));
    }
    const error = await r.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : `Request failed (${r.status}).`);
  }
  return r.json();
}

/** Poll a GET endpoint. `error` is set while the API is unreachable and clears on recovery. `reload` refetches now. */
export function usePoll<T>(path: string | null, ms = 2000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    const tick = async () => {
      try {
        const d = await api<T>(path);
        if (alive) { setData(d); setError(null); }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : String(e));
      }
    };
    tick();
    const t = setInterval(tick, ms);
    return () => { alive = false; clearInterval(t); };
  }, [path, ms, nonce]);
  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data, error, reload };
}
