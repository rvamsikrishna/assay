import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";

import { eventsUrl } from "../api";
import { errorMessage } from "./format";

/** The server's change counter, pushed over server-sent events. Pages refetch when it moves. */
export function useChangeVersion(): number {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const source = new EventSource(eventsUrl(-1));
    source.onmessage = (event: MessageEvent<string>) => {
      try {
        const data = JSON.parse(event.data) as { version?: unknown };
        if (typeof data.version === "number") setVersion(data.version);
      } catch {
        // ignore malformed events; the next one carries the full version
      }
    };
    return () => {
      source.close();
    };
  }, []);
  return version;
}

export interface Resource<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

interface Loaded<T> {
  request: string;
  data: T | null;
  error: string | null;
}

/** Fetch with `load` whenever `key` changes; keeps the previous data while reloading. */
export function useResource<T>(load: () => Promise<T>, key: string): Resource<T> {
  const [nonce, setNonce] = useState(0);
  const [loaded, setLoaded] = useState<Loaded<T>>({ request: "", data: null, error: null });
  const loadRef = useRef(load);
  useLayoutEffect(() => {
    loadRef.current = load;
  });
  const request = `${key}#${nonce}`;

  useEffect(() => {
    let cancelled = false;
    loadRef.current().then(
      (data) => {
        if (!cancelled) setLoaded({ request, data, error: null });
      },
      (err: unknown) => {
        if (!cancelled) setLoaded((previous) => ({ request, data: previous.data, error: errorMessage(err) }));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [request]);

  const reload = useCallback(() => {
    setNonce((n) => n + 1);
  }, []);
  return {
    data: loaded.data,
    error: loaded.error,
    loading: loaded.request !== request,
    reload,
  };
}

/**
 * The same object for as long as its content stays the same. A page refetches on every change
 * anywhere in the app (another PR's analysis moving along, say); views that are costly to
 * redraw, like the diagram, keep their state when what they show did not change.
 */
export function useStable<T>(value: T): T {
  const key = JSON.stringify(value);
  const [kept, setKept] = useState({ key, value });
  if (kept.key !== key) {
    setKept({ key, value });
    return value;
  }
  return kept.value;
}

function subscribe(callback: () => void): () => void {
  window.addEventListener("popstate", callback);
  return () => {
    window.removeEventListener("popstate", callback);
  };
}

export function usePath(): string {
  return useSyncExternalStore(subscribe, () => window.location.pathname);
}

export function navigate(path: string): void {
  if (window.location.pathname !== path) {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }
}
