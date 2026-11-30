"use client";
import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { api, SESSION_EXPIRED, setCsrfToken } from "@/lib/api";

type User = { username: string; role: string; permissions: string[] };
type Session = { user: User; csrf_token: string };
const AuthContext = createContext<User | null>(null);

export function useAuth() {
  const user = useContext(AuthContext);
  if (!user) throw new Error("Sign in is required.");
  return user;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function remember(value: Session | null) {
    setCsrfToken(value?.csrf_token ?? "");
    setSession(value);
  }

  useEffect(() => {
    let active = true;
    const expired = () => { if (active) remember(null); };
    window.addEventListener(SESSION_EXPIRED, expired);
    api<Session>("/api/auth/me")
      .then((value) => { if (active) remember(value); })
      .catch(() => { if (active) remember(null); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; window.removeEventListener(SESSION_EXPIRED, expired); };
  }, []);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      remember(await api<Session>("/api/auth/login", { username: data.get("username"), password: data.get("password") }));
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to sign in."); }
    finally { setBusy(false); }
  }

  async function signOut() {
    setBusy(true);
    setError(null);
    try { await api("/api/auth/logout", {}); remember(null); }
    catch (e) { setError(e instanceof Error ? e.message : "Unable to sign out."); }
    finally { setBusy(false); }
  }

  if (loading) return <main className="mx-auto max-w-md px-6 py-20" role="status">Checking your session…</main>;
  if (!session) return (
    <main className="mx-auto flex min-h-screen max-w-md items-center px-6 py-12">
      <section className="w-full rounded-lg border border-border bg-surface p-6" aria-labelledby="sign-in-title">
        <p className="text-[13px] font-semibold tracking-[0.18em] text-accent">ORBIT</p>
        <h1 id="sign-in-title" className="mt-5 text-2xl font-semibold">Sign in</h1>
        <p className="mt-2 text-sm text-muted">Review incidents and manage remediation with your team.</p>
        <form onSubmit={signIn} className="mt-6 space-y-4" aria-busy={busy}>
          <div>
            <label htmlFor="username" className="mb-1.5 block text-sm font-medium">Username</label>
            <input id="username" name="username" autoComplete="username" required maxLength={64} autoCapitalize="none" spellCheck={false}
              className="min-h-11 w-full rounded-md border border-border bg-background px-3 text-base focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent" />
          </div>
          <div>
            <label htmlFor="password" className="mb-1.5 block text-sm font-medium">Password</label>
            <input id="password" name="password" type="password" autoComplete="current-password" required maxLength={1024}
              aria-describedby={error ? "sign-in-error" : undefined}
              className="min-h-11 w-full rounded-md border border-border bg-background px-3 text-base focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent" />
          </div>
          {error && <p id="sign-in-error" role="alert" className="text-sm text-bad">{error}</p>}
          <button type="submit" disabled={busy} className="min-h-11 w-full rounded-md bg-accent px-4 font-semibold text-background hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:opacity-50">
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </section>
    </main>
  );

  return (
    <AuthContext.Provider value={session.user}>
      <div className="border-b border-border bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 px-4 py-1 sm:px-6">
          <p className="text-[13px]"><span className="font-medium">{session.user.username}</span> <span className="text-muted">· {session.user.role}</span></p>
          <button onClick={signOut} disabled={busy} className="min-h-11 rounded-md px-3 text-[13px] text-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50">{busy ? "Signing out…" : "Sign out"}</button>
        </div>
        {error && <p role="alert" className="mx-auto max-w-7xl px-4 pb-2 text-sm text-bad">{error}</p>}
      </div>
      {children}
    </AuthContext.Provider>
  );
}
